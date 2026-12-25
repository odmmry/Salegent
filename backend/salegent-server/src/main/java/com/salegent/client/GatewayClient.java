package com.salegent.client;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.salegent.entity.Payment;
import com.salegent.entity.Refund;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Component;
import org.springframework.http.client.SimpleClientHttpRequestFactory;
import org.springframework.web.client.RestClient;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.time.Duration;
import java.time.Instant;
import java.util.HexFormat;
import java.util.Map;

/** 网关协议使用独立密钥。签名覆盖消息用途、时间戳和实际传输字节。 */
@Component
@Profile("mysql")
public class GatewayClient {
    private final RestClient http;
    private final ObjectMapper json;
    private final SecretKeySpec key;

    public GatewayClient(@Value("${salegent.gateway.key}") String secret,
                         @Value("${salegent.gateway.url:http://127.0.0.1:18082}") String url, ObjectMapper json) {
        var factory = new SimpleClientHttpRequestFactory();
        factory.setConnectTimeout(Duration.ofSeconds(1));
        factory.setReadTimeout(Duration.ofSeconds(2));
        this.http = RestClient.builder().baseUrl(url).requestFactory(factory).build();
        this.json = json;
        this.key = new SecretKeySpec(secret.getBytes(StandardCharsets.UTF_8), "HmacSHA256");
    }

    public record Statement(String orderId, java.util.List<Payment> payments) {}

    public Statement statement(String orderId) {
        return send("/statement", Map.of("orderId", orderId), Statement.class);
    }

    public Payment query(String id) {
        return send("/query", Map.of("paymentId", id), Payment.class);
    }

    public Payment submit(Payment p) {
        return send("/submit", Map.of("paymentId", p.getPaymentId(), "orderId", p.getOrderId(),
                "amountFen", p.getAmountFen(), "deadline", p.getDeadline(), "scenario", p.getScenario()), Payment.class);
    }

    public String refund(Refund r) {
        var result = send("/refund", Map.of("refundId", r.getRefundId(), "paymentId", r.getPaymentId(),
                "orderId", r.getOrderId(), "transactionId", r.getTransactionId(),
                "currency", "CNY", "amountFen", r.getAmountFen()), Receipt.class);
        if (!r.getRefundId().equals(result.refundId()) || !r.getPaymentId().equals(result.paymentId())
                || !r.getTransactionId().equals(result.transactionId()) || !r.getOrderId().equals(result.orderId())
                || !"REFUNDED".equals(result.status()) || !"CNY".equals(result.currency())
                || result.amountFen() != r.getAmountFen() || result.receipt() == null)
            throw new IllegalStateException("退款回执与申请不一致");
        return result.receipt().toString();
    }

    private record Receipt(String refundId, String paymentId, String orderId, String transactionId,
                           String currency, long amountFen, String status, java.util.UUID receipt) {}

    private <T> T send(String path, Map<String, Object> payload, Class<T> type) {
        try {
            byte[] body = json.writeValueAsBytes(payload);
            String stamp = Long.toString(Instant.now().getEpochSecond());
            var response = http.post().uri(path).contentType(org.springframework.http.MediaType.APPLICATION_JSON)
                    .header("X-Time", stamp).header("X-Sign", HexFormat.of().formatHex(sign(path, stamp, body)))
                    .body(body).retrieve().toEntity(byte[].class);
            var headers = response.getHeaders();
            byte[] result = response.getBody();
            if (!valid("result", headers.getFirst("X-Time"), headers.getFirst("X-Sign"), result))
                throw new IllegalStateException("支付网关响应验签失败");
            return json.readValue(result, type);
        } catch (IOException ex) {
            throw new IllegalStateException("无法解析网关消息", ex);
        }
    }

    public boolean valid(String kind, String stamp, String signature, byte[] body) {
        if (stamp == null || signature == null || signature.length() != 64 || body == null) return false;
        try {
            long now = Instant.now().getEpochSecond(), sent = Long.parseLong(stamp);
            return sent >= now - 60 && sent <= now + 60
                    && MessageDigest.isEqual(sign(kind, stamp, body), HexFormat.of().parseHex(signature));
        } catch (IllegalArgumentException ex) {
            return false;
        }
    }

    private byte[] sign(String kind, String stamp, byte[] body) {
        try {
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(key);
            mac.update((kind + "\n" + stamp + "\n").getBytes(StandardCharsets.UTF_8));
            return mac.doFinal(body);
        } catch (GeneralSecurityException ex) {
            throw new IllegalStateException(ex);
        }
    }
}
