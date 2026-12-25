package com.salegent.tracking;

import org.springframework.web.server.ResponseStatusException;
import static org.springframework.http.HttpStatus.*;

/** 一个包裹的完整轨迹。已签收的包裹允许补录更早的运输记录，禁止覆盖原始时间。 */
public record Track(String trackingNo, long shippedAt, Long transitAt, Long deliveredAt, int revision) {
    public enum Stage { IN_TRANSIT, DELIVERED }
    public record Notice(long shippedAt, Long occurredAt) {}

    public Track record(Stage stage, Notice notice, long now) {
        if (notice.shippedAt() != shippedAt) throw new ResponseStatusException(CONFLICT, "运单发货时间冲突");
        Long previous = stage == Stage.IN_TRANSIT ? transitAt : deliveredAt;
        if (previous != null) {
            if (notice.occurredAt() != null && !previous.equals(notice.occurredAt()))
                throw new ResponseStatusException(CONFLICT, "同一节点时间冲突");
            return this;
        }
        long time = notice.occurredAt() == null ? now : notice.occurredAt();
        if (shippedAt <= 0 || time < shippedAt || time > now)
            throw new ResponseStatusException(BAD_REQUEST, "事件时间超出范围");
        Long transit = stage == Stage.IN_TRANSIT ? Long.valueOf(time) : transitAt;
        Long delivery = stage == Stage.DELIVERED ? Long.valueOf(time) : deliveredAt;
        if (transit != null && delivery != null && transit > delivery)
            throw new ResponseStatusException(CONFLICT, "运输不能晚于签收");
        return new Track(trackingNo, shippedAt, transit, delivery, revision + 1);
    }
}
