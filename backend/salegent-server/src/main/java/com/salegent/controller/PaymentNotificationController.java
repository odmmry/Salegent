package com.salegent.controller;

import com.salegent.client.GatewayClient;
import com.salegent.service.PaymentService;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;
import java.nio.charset.StandardCharsets;

/** 验签后仅用支付单号触发主动查询，绝不从回调直接采信扣款结果。 */
@RestController
@Profile("mysql")
@RequiredArgsConstructor
public class PaymentNotificationController {
    private final GatewayClient gateway;
    private final PaymentService payments;

    @PostMapping("/api/payment/notify")
    public ResponseEntity<Void> notify(@RequestHeader(value="X-Time", required=false) String stamp,
                                       @RequestHeader(value="X-Sign", required=false) String signature,
                                       @RequestBody byte[] body) {
        if (!gateway.valid("notify", stamp, signature, body)) return ResponseEntity.status(401).build();
        payments.reconcile(new String(body, StandardCharsets.US_ASCII));
        return ResponseEntity.noContent().build();
    }
}
