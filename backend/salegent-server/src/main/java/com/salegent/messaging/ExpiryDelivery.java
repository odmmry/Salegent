package com.salegent.messaging;

import com.rabbitmq.client.Channel;
import com.rabbitmq.client.DeliverCallback;
import com.rabbitmq.client.Delivery;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.dao.PessimisticLockingFailureException;
import org.springframework.jdbc.CannotGetJdbcConnectionException;
import org.springframework.transaction.CannotCreateTransactionException;
import org.springframework.transaction.TransactionSystemException;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.sql.SQLException;
import java.sql.SQLRecoverableException;
import java.sql.SQLTransientConnectionException;
import java.util.UUID;
import java.util.List;
import java.util.Set;
import java.util.HashSet;

/** 一个通道一个回调，RabbitMQ 客户端按通道串行执行。退避时事务已经结束，不占用 JDBC 连接。 */
@Slf4j
@RequiredArgsConstructor
final class ExpiryDelivery implements DeliverCallback {
    interface Pause {
        void sleep(long millis) throws InterruptedException;
    }

    private final Channel channel;
    private final ExpiryProcessor processor;
    private final Pause pause;
    private int backoffMs = 250;

    static boolean temporaryDatabaseFailure(Throwable failure) {
        boolean unavailable = false;
        for (Throwable cause = failure; cause != null; cause = cause.getCause()) {
            if (cause instanceof CannotCreateTransactionException || cause instanceof CannotGetJdbcConnectionException
                    || cause instanceof PessimisticLockingFailureException)
                unavailable = true;
            if (cause instanceof SQLTransientConnectionException || cause instanceof SQLRecoverableException)
                return true;
            if (cause instanceof SQLException sql && sql.getSQLState() != null) {
                String state = sql.getSQLState();
                return com.salegent.service.DatabaseRole.writeFenced(sql) || state.startsWith("08") || state.equals("40001")
                        || sql.getErrorCode() == 1205 || sql.getErrorCode() == 1213;
            }
        }
        // 回滚本身因连接关闭失败时，Spring 另存业务调用抛出的原始异常。
        if (failure instanceof TransactionSystemException tx && tx.getApplicationException() != null)
            return temporaryDatabaseFailure(tx.getApplicationException());
        return unavailable;
    }

    private static String orderId(Delivery message) {
        String id = UUID.fromString(new String(message.getBody(), StandardCharsets.UTF_8)).toString();
        if (!id.equals(message.getProperties().getMessageId())) throw new IllegalArgumentException();
        return id;
    }

    void batch(List<Delivery> messages) throws IOException {
        Set<String> changed;
        List<String> ids;
        try {
            ids = messages.stream().map(ExpiryDelivery::orderId).toList();
            changed = new HashSet<>(processor.handleBatch(ids.stream().distinct().sorted().toList()));
        } catch (RuntimeException ex) {
            // 批次事务已回滚或提交结果未知。逐条重读回执，单独处理早到、数据库故障及毒消息。
            log.warn("expiry_queue batch_fallback ({})", ex.getClass().getSimpleName());
            // 由批缓冲统一处理 ACK 异常，避免在单条与批量入口各计一次失败。
            for (var message : messages) settle(message.getEnvelope().getDeliveryTag(), message);
            return;
        }
        backoffMs = 250;
        for (String id : ids)
            log.info("expiry_queue {} batch_size={}", changed.remove(id) ? "processed" : "duplicate_or_unknown", ids.size());
        // 只确认当前批次中的 tag。确认失败不在同一通道重做已提交的业务。
        for (var message : messages) channel.basicAck(message.getEnvelope().getDeliveryTag(), false);
    }

    @Override
    public void handle(String consumerTag, Delivery message) throws IOException {
        long tag = message.getEnvelope().getDeliveryTag();
        try {
            settle(tag, message);
        } catch (IOException | RuntimeException ackFailure) {
            // ACK/NACK 失败时不能在新通道重用旧 tag。关闭本通道让未确认消息由代理重新投递。
            log.warn("expiry_queue settlement_failed ({})", ackFailure.getClass().getSimpleName());
            if (channel.isOpen()) channel.abort();
            throw ackFailure;
        }
    }

    private void settle(long tag, Delivery message) throws IOException {
        try {
            boolean changed = processor.handle(orderId(message));
            log.info("expiry_queue {}", changed ? "processed" : "duplicate_or_unknown");
        } catch (RuntimeException ex) {
            // 队列计时和订单时钟可能不一致。事务已回滚，稍后重投时重新读取截止时间。
            boolean early = ex instanceof ExpiryProcessor.NotDueYet;
            if (early || temporaryDatabaseFailure(ex)) {
                int wait = backoffMs;
                backoffMs = Math.min(wait * 2, 2000);
                try {
                    pause.sleep(wait);
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                    throw new IOException("消费通道停止", interrupted);
                }
                channel.basicNack(tag, false, true);
                log.warn("expiry_queue {} wait_ms={}", early ? "early_requeue" : "db_requeue", wait);
            } else {
                channel.basicReject(tag, false);
                log.error("expiry_queue parked ({})", ex.getClass().getSimpleName());
            }
            return;
        }
        backoffMs = 250;
        channel.basicAck(tag, false);
    }
}
