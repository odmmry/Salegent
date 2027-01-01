package com.salegent.messaging;

import com.rabbitmq.client.*;
import jakarta.annotation.PostConstruct;
import jakarta.annotation.PreDestroy;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Component;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.UUID;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicBoolean;

/** 订单创建事件通过持久队列等待到期，死信转入关单队列。独立线程保证断连不阻塞支付核查。 */
@Slf4j
@Component
@Profile("mysql")
@ConditionalOnProperty(name="salegent.rabbit.enabled", havingValue="true")
public class ExpiryBroker {
    private final ExpiryLeases leases;
    private final int batchSize, pollMs, concurrency, prefetch;
    private final ExpiryProcessor processor;
    private final ExpiryTopology topology;
    private final String delay, ready, parking;
    private final ConnectionFactory factory = new ConnectionFactory();
    private final ScheduledExecutorService worker = Executors.newSingleThreadScheduledExecutor(
            r -> new Thread(r, "salegent-expiry-outbox"));
    private Connection connection;
    private Channel publisher;
    private final ArrayList<Channel> consumers = new ArrayList<>();
    private AtomicBoolean returned;

    public ExpiryBroker(ExpiryLeases leases, ExpiryProcessor processor,
                        @Value("${salegent.rabbit.batch:64}") int batchSize,
                        @Value("${salegent.rabbit.poll-ms:100}") int pollMs,
                        @Value("${salegent.rabbit.consumers:3}") int concurrency,
                        @Value("${salegent.rabbit.prefetch:8}") int prefetch,
                        @Value("${salegent.rabbit.password}") String password,
                        @Value("${salegent.rabbit.port:15672}") int port,
                        @Value("${salegent.rabbit.host:127.0.0.1}") String host,
                        @Value("${salegent.rabbit.addresses:}") String addresses,
                        @Value("${salegent.rabbit.quorum:false}") boolean quorum,
                        @Value("${salegent.rabbit.namespace:salegent}") String prefix) {
        if (batchSize < 1 || batchSize > 256 || pollMs < 10 || pollMs > 60000 ||
                concurrency < 1 || concurrency > 16 || prefetch < 1 || prefetch > 256)
            throw new IllegalArgumentException("请检查 RabbitMQ 批次、轮询或消费参数");
        this.leases = leases;
        this.batchSize = batchSize;
        this.pollMs = pollMs;
        this.concurrency = concurrency;
        this.prefetch = prefetch;
        this.processor = processor;
        if (password.isBlank()) throw new IllegalStateException("请检查 RabbitMQ 本地配置");
        topology = ExpiryTopology.from(host, port, addresses, prefix, quorum);
        delay = topology.name() + "delay";
        ready = topology.name() + "ready";
        parking = topology.name() + "failed";
        factory.setChannelRpcTimeout(5000);
        factory.setUsername("salegent");
        factory.setPassword(password);
        factory.setConnectionTimeout(1500);
        factory.setHandshakeTimeout(3000);
        factory.setRequestedHeartbeat(10);
        factory.setAutomaticRecoveryEnabled(false);
    }

    @PostConstruct
    void start() {
        worker.execute(this::publish);
    }

    private synchronized void connect() throws Exception {
        if (worker.isShutdown()) throw new InterruptedException();
        if (publisher != null && publisher.isOpen() && consumers.size() == concurrency
                && consumers.stream().allMatch(Channel::isOpen)) return;
        disconnect();
        connection = factory.newConnection(topology.addresses(), "salegent-order-expiry");
        publisher = connection.createChannel();
        publisher.queueDeclare(parking, true, false, false, topology.arguments(null));
        publisher.queueDeclare(ready, true, false, false, topology.arguments(parking));
        publisher.queueDeclare(delay, true, false, false, topology.arguments(ready));
        publisher.confirmSelect();
        var channelReturned = new AtomicBoolean();
        publisher.addReturnListener(msg -> channelReturned.set(true));
        returned = channelReturned;
        // 每个通道独立串行处理和 ACK。跨通道可并行，不共享 delivery tag。
        for (int i = 0; i < concurrency; i++) {
            Channel channel = connection.createChannel();
            channel.basicQos(prefetch);
            var delivery = new ExpiryDelivery(channel, processor, Thread::sleep);
            channel.basicConsume(ready, false, prefetch == 1 ? delivery : new ExpiryBuffer(channel, delivery),
                    tag -> channel.abort());
            consumers.add(channel);
        }
        log.info("expiry_queue connected batch={} consumers={} prefetch={} poll_ms={}",
                batchSize, concurrency, prefetch, pollMs);
    }

    static boolean publishBatch(ExpiryLeases leases, Channel publisher, AtomicBoolean returned,
                                String delay, String ready, int size) throws Exception {
        String token = UUID.randomUUID().toString();
        var claims = leases.acquire(size, token);
        if (claims.isEmpty()) return false;
        returned.set(false);
        for (var row : claims) {
            String id = row.getOrderId();
            long wait = row.getDeadline()*1000 - System.currentTimeMillis();
            var props = new AMQP.BasicProperties.Builder().deliveryMode(2).messageId(id)
                    .expiration(wait > 0 ? Long.toString(wait) : null).build();
            publisher.basicPublish("", wait > 0 ? delay : ready, true, props, id.getBytes(StandardCharsets.UTF_8));
        }
        // 退回或否认时整批允许重投。过期重领后旧令牌只能确认尚未被接管的行。
        publisher.waitForConfirmsOrDie(3000);
        if (returned.get()) throw new IOException("到期队列不存在");
        int saved = leases.confirm(claims, token);
        if (saved != claims.size()) log.warn("expiry_queue stale_claims {}", claims.size() - saved);
        return claims.size() == size;
    }

    private void publish() {
        int wait = pollMs;
        try {
            connect();
            if (publishBatch(leases, publisher, returned, delay, ready, batchSize)) wait = 0;
        } catch (Exception e) {
            wait = 1000;
            log.warn("expiry_queue publisher_retry ({})", e.getClass().getSimpleName());
            // 数据库不可用时保留健康的消费通道，避免断开连接绕过消费退避、重排所有预取消息。
            if (!ExpiryDelivery.temporaryDatabaseFailure(e)) disconnect();
        } finally {
            // 有积压时立即继续，空闲时短轮询，故障时退避。单线程避免共享发布通道。
            if (!worker.isShutdown()) worker.schedule(this::publish, wait, TimeUnit.MILLISECONDS);
        }
    }

    private synchronized void disconnect() {
        if (connection != null) connection.abort(1000);
        consumers.clear();
        publisher = null;
        connection = null;
    }

    @PreDestroy
    void stop() {
        worker.shutdownNow();
        disconnect();
    }
}
