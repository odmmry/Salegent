package com.salegent.messaging;

import com.rabbitmq.client.*;
import com.salegent.mapper.ExpiryMapper;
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
    private final ExpiryMapper events;
    private final ExpiryProcessor processor;
    private final ExpiryTopology topology;
    private final String delay, ready, parking;
    private final ConnectionFactory factory = new ConnectionFactory();
    private final ScheduledExecutorService worker = Executors.newSingleThreadScheduledExecutor(
            r -> new Thread(r, "salegent-expiry-outbox"));
    private Connection connection;
    private Channel publisher, consumer;
    private AtomicBoolean returned;

    public ExpiryBroker(ExpiryMapper events, ExpiryProcessor processor,
                        @Value("${salegent.rabbit.password}") String password,
                        @Value("${salegent.rabbit.port:15672}") int port,
                        @Value("${salegent.rabbit.host:127.0.0.1}") String host,
                        @Value("${salegent.rabbit.addresses:}") String addresses,
                        @Value("${salegent.rabbit.quorum:false}") boolean quorum,
                        @Value("${salegent.rabbit.namespace:salegent}") String prefix) {
        this.events = events;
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
        worker.scheduleWithFixedDelay(this::publish, 0, 1000, TimeUnit.MILLISECONDS);
    }

    private void connect() throws Exception {
        if (publisher != null && publisher.isOpen() && consumer != null && consumer.isOpen()) return;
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
        Channel channel = connection.createChannel();
        channel.basicQos(8);
        channel.basicConsume(ready, false, (tag, msg) -> consume(channel, msg),
                tag -> channel.abort());
        consumer = channel;
        log.info("expiry_queue connected");
    }

    private record Claim(String id, String token, long deadline) {}

    // 每轮至多 4 批，每批上限由 pending 的 LIMIT 32 决定。网络等待期间没有数据库事务。
    static boolean publishBatch(ExpiryMapper events, Channel publisher, AtomicBoolean returned,
                                String delay, String ready) throws Exception {
        var claims = new ArrayList<Claim>();
        returned.set(false);
        for (var row : events.pending()) {
            String id = row.getOrderId();
            String token = UUID.randomUUID().toString();
            if (events.claim(id, token) == 0) continue;
            long wait = row.getDeadline()*1000 - System.currentTimeMillis();
            var props = new AMQP.BasicProperties.Builder().deliveryMode(2).messageId(id)
                    .expiration(wait > 0 ? Long.toString(wait) : null).build();
            publisher.basicPublish("", wait > 0 ? delay : ready, true, props, id.getBytes(StandardCharsets.UTF_8));
            claims.add(new Claim(id, token, row.getDeadline()));
        }
        if (claims.isEmpty()) return false;
        // 一个退回或否认使整批保留重投资格。消费端仍按订单号排重。
        publisher.waitForConfirmsOrDie(3000);
        if (returned.get()) throw new IOException("到期队列不存在");
        for (var row : claims) events.confirmed(row.id(), row.token(), row.deadline());
        return claims.size() == 32;
    }

    private void publish() {
        try {
            connect();
            for (int batch = 0; batch < 4; batch++) {
                if (!publishBatch(events, publisher, returned, delay, ready)) break;
            }
        } catch (Exception e) {
            // 未确认或确认后未记账的消息允许重投，旧发布者不能覆盖已接手的领取标记。
            log.warn("expiry_queue publisher_retry ({})", e.getClass().getSimpleName());
            disconnect();
        }
    }

    private void consume(Channel channel, Delivery msg) throws IOException {
        long tag = msg.getEnvelope().getDeliveryTag();
        try {
            String id = UUID.fromString(new String(msg.getBody(), StandardCharsets.UTF_8)).toString();
            if (!id.equals(msg.getProperties().getMessageId())) throw new IllegalArgumentException();
            boolean changed = processor.handle(id);
            log.info("expiry_queue {}", changed ? "processed" : "duplicate_or_unknown");
        } catch (RuntimeException ex) {
            // 不无限重排故障消息。保留到异常队列供排查，MySQL 定时扫描仍负责遗漏的关单。
            log.error("expiry_queue parked ({})", ex.getClass().getSimpleName());
            channel.basicReject(tag, false);
            return;
        }
        channel.basicAck(tag, false);
    }

    private synchronized void disconnect() {
        if (connection != null) connection.abort(1000);
        consumer = publisher = null;
    }

    @PreDestroy
    void stop() {
        worker.shutdownNow();
        disconnect();
    }
}
