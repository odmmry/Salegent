package com.salegent.cache;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.salegent.mapper.ProductMapper.Content;
import io.lettuce.core.ClientOptions;
import io.lettuce.core.RedisClient;
import io.lettuce.core.RedisURI;
import io.lettuce.core.api.StatefulRedisConnection;
import jakarta.annotation.PreDestroy;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Component;

import java.io.IOException;
import java.time.Duration;
import java.util.concurrent.ThreadLocalRandom;

/** 只缓存商品资料。版本来自同一只读事务，旧读者即使延迟回填也写不到新版本键上。 */
@Component
@Profile("mysql")
@Slf4j
public class CatalogCache {
    public interface Source { Content load() throws IOException; }
    private final ObjectMapper json;
    private final RedisClient client;
    private volatile StatefulRedisConnection<String, String> connection;
    private volatile long retryAt;
    private final Object fill = new Object();
    private final boolean localEnabled;
    private volatile Entry last;

    /** 只保留最近一份只读资料，价格、库存、上下架和可编辑表单不进入进程缓存。 */
    private record Entry(String version, Content value, long expires) {
        boolean matches(String generation) {
            return version.equals(generation) && System.nanoTime() - expires < 0;
        }
    }

    public CatalogCache(ObjectMapper json, @Value("${salegent.redis.enabled}") boolean enabled,
                        @Value("${salegent.redis.password}") String password,
                        @Value("${salegent.redis.port:16379}") int port,
                        @Value("${salegent.redis.local:${salegent.redis.enabled:false}}") boolean localEnabled) {
        this.localEnabled = localEnabled;
        this.json = json;
        if (!enabled) { client = null; return; }
        if (password.isBlank()) throw new IllegalStateException("缺少本机 Redis 口令");
        var uri = RedisURI.Builder.redis(System.getenv().getOrDefault("SALEGENT_REDIS_HOST", "127.0.0.1"), port).withPassword(password.toCharArray())
                .withTimeout(Duration.ofMillis(180)).build();
        client = RedisClient.create(uri);
        client.setOptions(ClientOptions.builder()
                .disconnectedBehavior(ClientOptions.DisconnectedBehavior.REJECT_COMMANDS).build());
    }

    /** 未显式指定时本地层跟随 Redis 开关。允许仅启用 JVM，Redis 故障时仍沿用直查降级。 */
    public boolean enabled() {
        return client == null ? localEnabled : System.currentTimeMillis() >= retryAt;
    }

    private synchronized StatefulRedisConnection<String,String> connect() {
        if (connection == null && enabled()) connection = client.connect();
        return connection;
    }

    private void unavailable(Exception e) {
        retryAt = System.currentTimeMillis() + 3000;
        log.warn("catalog_cache fallback mysql ({})", e.getClass().getSimpleName());
    }

    private Content read(String key) {
        if (client == null || !enabled()) return null;
        try {
            var conn = connection != null ? connection : connect();
            if (conn == null) return null;
            String value = conn.sync().get(key);
            if (value == null) return null;
            Content hit = json.readValue(value, Content.class);
            if (hit != null && hit.definition() != null && hit.products() != null) return hit;
        } catch (IOException e) {
            log.warn("catalog_cache invalid_json，重新构建商品资料");
        } catch (RuntimeException e) { unavailable(e); }
        return null;
    }

    private Content observed(Content value, String source) {
        String trace = org.slf4j.MDC.get("salegentTrace");
        if (trace != null) {
            log.info("{\"event\":\"catalog_source\",\"trace_id\":\"{}\",\"source\":\"{}\"}", trace, source);
        }
        return value;
    }

    public Content get(String generation, Source source) throws IOException {
        if (!enabled() || generation == null) return observed(source.load(), "mysql");
        String key = "salegent:catalog:v1:" + generation;
        Entry entry = last;
        if (entry != null && entry.matches(generation)) return observed(entry.value(), "jvm");
        // 无本机缓存时仍允许 Redis 命中并发执行。
        if (!localEnabled) {
            Content hit = read(key);
            if (hit != null) return observed(hit, "redis");
            if (!enabled()) return observed(source.load(), "mysql");
        }
        synchronized (fill) {
            entry = last;
            if (entry != null && entry.matches(generation)) return observed(entry.value(), "jvm");
            Content content = read(key);
            String origin = content == null ? "mysql" : "redis";
            if (content == null) {
                content = source.load();
                if (enabled() && connection != null) {
                    try {
                        connection.sync().setex(key, ThreadLocalRandom.current().nextLong(240, 301),
                                json.writeValueAsString(content));
                    } catch (IOException | RuntimeException e) { unavailable(e); }
                }
            }
            if (localEnabled) last = new Entry(generation, content, System.nanoTime()+30_000_000_000L);
            return observed(content, origin);
        }
    }

    @PreDestroy
    public void close() {
        if (connection != null) connection.close();
        if (client != null) client.shutdown();
    }
}
