package com.salegent.messaging;

import com.rabbitmq.client.Channel;
import com.rabbitmq.client.DeliverCallback;
import com.rabbitmq.client.Delivery;
import lombok.extern.slf4j.Slf4j;
import java.io.IOException;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;

/** 一通道一串行任务，缓冲上限由 basicQos 控制。不跨通道攒批，不在等待消息时占数据库连接。 */
@Slf4j
final class ExpiryBuffer implements DeliverCallback {
    private final Channel channel;
    private final ExpiryDelivery delivery;
    private final ArrayDeque<Delivery> queue = new ArrayDeque<>();
    private final ScheduledExecutorService worker = Executors.newSingleThreadScheduledExecutor(
            r -> Thread.ofPlatform().daemon().name("salegent-expiry-delivery").unstarted(r));
    private boolean running;

    ExpiryBuffer(Channel channel, ExpiryDelivery delivery) {
        this.channel = channel;
        this.delivery = delivery;
        channel.addShutdownListener(cause -> stop());
    }

    private synchronized void stop() {
        // 旧通道未确认的 tag 由 RabbitMQ 重投，不将旧通道的处理任务交给新连接。
        queue.clear();
        worker.shutdown();
    }

    @Override
    public synchronized void handle(String consumerTag, Delivery message) {
        if (worker.isShutdown()) return;
        queue.addLast(message);
        if (!running) {
            running = true;
            worker.schedule(this::drain, 3, TimeUnit.MILLISECONDS);
        }
    }

    private void drain() {
        var batch = new ArrayList<Delivery>(8);
        synchronized (this) {
            while (!queue.isEmpty() && batch.size() < 8) batch.add(queue.removeFirst());
        }
        if (batch.isEmpty() || !channel.isOpen()) return;
        try {
            if (batch.size() == 1) delivery.handle("", batch.getFirst());
            else delivery.batch(batch);
        } catch (IOException | RuntimeException failure) {
            if (batch.size() > 1) log.warn("expiry_queue settlement_failed ({})", failure.getClass().getSimpleName());
            try {
                if (channel.isOpen()) channel.abort();
            } catch (IOException | RuntimeException closed) {
                log.warn("expiry_queue channel_close_failed ({})", closed.getClass().getSimpleName());
            }
            return;
        }
        synchronized (this) {
            running = !queue.isEmpty();
            if (running && !worker.isShutdown()) worker.execute(this::drain);
        }
    }
}
