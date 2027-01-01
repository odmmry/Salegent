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
import java.util.Map;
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
    private final String delay, ready, parking;
    private final ConnectionFactory factory = new ConnectionFactory();
    private final ScheduledExecutorService worker = Executors.newSingleThreadScheduledExecutor(
            r -> new Thread(r, "salegent-expiry-outbox"));
    private Connection connection;
    private Channel publisher, consumer;
    private final AtomicBoolean returned = new AtomicBoolean();

    public ExpiryBroker(ExpiryMapper events, ExpiryProcessor processor,
                        @Value("${salegent.rabbit.password}") String password,
                        @Value("${salegent.rabbit.port:15672}") int port,
                        @Value("${salegent.rabbit.namespace:salegent}") String prefix) {
        this.events = events;
        this.processor = processor;
        if (password.isBlank() || !prefix.matches("[a-zA-Z0-9_-]{1,64}")) {
            throw new IllegalStateException("请检查 RabbitMQ 本地配置");
        }
        delay = prefix + ".expiry.delay";
        ready = prefix + ".expiry.ready";
        parking = prefix + ".expiry.failed";
        factory.setHost(System.getenv().getOrDefault("SALEGENT_RABBIT_HOST", "127.0.0.1"));
        factory.setPort(port);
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
        connection = factory.newConnection("salegent-order-expiry");
        publisher = connection.createChannel();
        publisher.queueDeclare(parking, true, false, false, Map.of());
        publisher.queueDeclare(ready, true, false, false, deadLetter(parking));
        publisher.queueDeclare(delay, true, false, false, deadLetter(ready));
        publisher.confirmSelect();
        publisher.addReturnListener(msg -> returned.set(true));
        Channel channel = connection.createChannel();
        channel.basicQos(8);
        channel.basicConsume(ready, false, (tag, msg) -> consume(channel, msg),
                tag -> channel.abort());
        consumer = channel;
        log.info("expiry_queue connected");
    }

    private Map<String,Object> deadLetter(String queue) {
        return Map.of("x-dead-letter-exchange", "", "x-dead-letter-routing-key", queue);
    }

    private void publish() {
        try {
            connect();
            for (var row : events.pending()) {
                String id = row.getOrderId();
                String token = UUID.randomUUID().toString();
                if (events.claim(id, token) == 0) continue;
                long wait = row.getDeadline()*1000 - System.currentTimeMillis();
                var props = new AMQP.BasicProperties.Builder().deliveryMode(2).messageId(id)
                        .expiration(wait > 0 ? Long.toString(wait) : null).build();
                returned.set(false);
                publisher.basicPublish("", wait > 0 ? delay : ready, true, props, id.getBytes(StandardCharsets.UTF_8));
                publisher.waitForConfirmsOrDie(3000);
                if (returned.get()) throw new IOException("到期队列不存在");
                events.confirmed(id, token, row.getDeadline());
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
