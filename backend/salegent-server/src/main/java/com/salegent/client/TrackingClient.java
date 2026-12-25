package com.salegent.client;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Profile;
import org.springframework.http.client.JdkClientHttpRequestFactory;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;
import java.net.URI;
import java.net.http.HttpClient;
import java.time.Duration;
import java.util.List;
import java.util.Set;

@Component
@Profile("mysql")
public class TrackingClient {
    public record Snapshot(String trackingNo, long shippedAt, Long transitAt, Long deliveredAt, int revision) {}
    public record Receipt(String trackingNo, int revision) {}
    private record Notice(long shippedAt) {}
    private final RestClient http;
    private volatile long lastDrained;
    private volatile Set<String> unsynced = Set.of();

    public TrackingClient(@Value("${SALEGENT_TRACKING_URL:http://127.0.0.1:18084}") String address,
                          @Value("${SALEGENT_TRACKING_KEY:}") String key) {
        URI origin = URI.create(address);
        if (origin.getHost() == null || !List.of("https", "http").contains(origin.getScheme())
                || origin.getUserInfo() != null || origin.getQuery() != null || origin.getFragment() != null
                || !List.of("", "/").contains(origin.getPath()))
            throw new IllegalArgumentException("请检查物流服务地址");
        var transport = new JdkClientHttpRequestFactory(HttpClient.newBuilder()
                .connectTimeout(Duration.ofMillis(600)).build());
        transport.setReadTimeout(Duration.ofSeconds(2));
        http = RestClient.builder().requestFactory(transport).baseUrl(address.replaceFirst("/$", "") + "/internal/v1")
                .defaultHeader("X-Tracking-Key", key).build();
    }

    public Snapshot simulate(String tracking, long shippedAt, String stage) {
        return http.put().uri("/tracks/{number}/{stage}", tracking, stage).body(new Notice(shippedAt))
                .retrieve().body(Snapshot.class);
    }

    public Snapshot[] pending(String after) {
        return http.get().uri("/pending?after={cursor}", after).retrieve().body(Snapshot[].class);
    }

    public void confirm(List<Receipt> receipts) {
        if (!receipts.isEmpty()) http.post().uri("/receipts").body(receipts).retrieve().toBodilessEntity();
    }

    /** 只有完整扫过待同步队列才恢复新鲜度，查询订单不用逐个访问物流服务。 */
    public boolean delayed(String number) {
        long last = lastDrained;
        return last == 0 || System.nanoTime() - last > Duration.ofSeconds(15).toNanos() || unsynced.contains(number);
    }

    public void drained(Set<String> rejected) {
        unsynced = Set.copyOf(rejected);
        lastDrained = System.nanoTime();
    }
    public void disconnected() { lastDrained = 0; }
}
