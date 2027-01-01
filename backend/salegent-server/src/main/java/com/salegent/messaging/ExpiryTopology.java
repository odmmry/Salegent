package com.salegent.messaging;

import com.rabbitmq.client.Address;
import java.util.Arrays;
import java.util.List;
import java.util.Map;

/** 新的仲裁队列使用独立命名空间，避免对存量 classic 队列作不兼容的重复声明。 */
record ExpiryTopology(List<Address> addresses, String name, boolean quorum) {
    static ExpiryTopology from(String hosts, int port, String servers, String prefix, boolean quorum) {
        if (!prefix.matches("[a-zA-Z0-9_-]{1,64}")) throw new IllegalArgumentException("无效的队列前缀");
        List<Address> endpoints = servers.isBlank() ? List.of(new Address(hosts, port)) :
                Arrays.stream(servers.split(",", -1)).map(String::trim).map(Address::parseAddress).distinct().toList();
        for (var endpoint : endpoints) {
            if (endpoint.getHost().isBlank() || endpoint.getPort() < 1 || endpoint.getPort() > 65535)
                throw new IllegalArgumentException("RabbitMQ 地址需要主机和端口");
        }
        return new ExpiryTopology(endpoints, prefix + (quorum ? ".quorum" : "") + ".expiry.", quorum);
    }

    Map<String, Object> arguments(String target) {
        if (target == null) return quorum ? Map.of("x-queue-type", "quorum") : Map.of();
        if (!quorum) return Map.of("x-dead-letter-exchange", "", "x-dead-letter-routing-key", target);
        return Map.of("x-queue-type", "quorum", "x-overflow", "reject-publish",
                "x-dead-letter-strategy", "at-least-once", "x-dead-letter-exchange", "",
                "x-dead-letter-routing-key", target);
    }
}
