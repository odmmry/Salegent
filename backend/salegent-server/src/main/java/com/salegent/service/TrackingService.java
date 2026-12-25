package com.salegent.service;

import com.salegent.client.TrackingClient;
import com.salegent.client.TrackingClient.Receipt;
import com.salegent.mapper.OrderMapper;
import com.salegent.service.OrderService.Stage;
import com.salegent.vo.OrderVO;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.context.annotation.Profile;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import org.springframework.web.client.RestClientException;
import org.springframework.web.server.ResponseStatusException;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.HashSet;
import static org.springframework.http.HttpStatus.*;

@Service
@Profile("mysql")
@RequiredArgsConstructor
@Slf4j
public class TrackingService {
    private final TrackingClient client;
    private final OrderService orders;
    private final OrderMapper mapper;
    private String cursor = "";
    private final Set<String> rejected = new HashSet<>();
    private boolean disconnected;

    /** 仓库只模拟承运方通知。跨进程调用不持有订单锁，结果落库时再核对运单与状态。 */
    public OrderVO simulate(String id, Stage target) {
        var row = mapper.forTracking(id);
        if (row == null) throw new ResponseStatusException(NOT_FOUND, "订单不存在");
        if (row.getTrackingNo() == null || row.getShippedAt() == null ||
                !Set.of("SHIPPED","IN_TRANSIT","DELIVERED","COMPLETED").contains(row.getStatus()))
            throw new ResponseStatusException(CONFLICT, "请先核对出库");
        if (row.getDeliveredAt() != null || target == Stage.IN_TRANSIT && row.getTransitAt() != null)
            return orders.advance(id, target);
        if (target == Stage.DELIVERED && row.getTransitAt() == null)
            throw new ResponseStatusException(CONFLICT, "请先模拟运输");
        try {
            var track = client.simulate(row.getTrackingNo(), row.getShippedAt(), target.name());
            if (track == null || !row.getTrackingNo().equals(track.trackingNo())
                    || (target == Stage.IN_TRANSIT ? track.transitAt() : track.deliveredAt()) == null)
                throw new ResponseStatusException(BAD_GATEWAY, "物流回执不匹配");
            return orders.applyTracking(track);
        } catch (RestClientException ex) {
            client.disconnected();
            throw new ResponseStatusException(SERVICE_UNAVAILABLE, "暂时无法核实物流回执，请刷新核对");
        }
    }

    /** 进程在提交和确认之间中断时会收到同一份快照。失败项留待下轮，游标继续前进。 */
    @Scheduled(fixedDelayString="${salegent.tracking.interval-ms:3000}", initialDelay=1000)
    public void reconcile() {
        try {
            var page = client.pending(cursor);
            if (page == null) throw new IllegalStateException("缺少物流响应");
            List<Receipt> receipts = new ArrayList<>();
            for (var track : page) {
                try {
                    orders.applyTracking(track);
                    receipts.add(new Receipt(track.trackingNo(), track.revision()));
                } catch (RuntimeException ex) {
                    rejected.add(track.trackingNo());
                    log.warn("物流轨迹尚未同步，运单末六位 {}，版本 {}，原因 {}",
                            track.trackingNo().substring(Math.max(0, track.trackingNo().length() - 6)),
                            track.revision(), ex.getClass().getSimpleName());
                }
            }
            client.confirm(receipts);
            if (page.length == 50) {
                cursor = page[page.length - 1].trackingNo();
            } else {
                cursor = "";
                client.drained(rejected);
                rejected.clear();
            }
            if (disconnected) log.info("物流同步连接已恢复");
            disconnected = false;
        } catch (RuntimeException ex) {
            client.disconnected();
            if (!disconnected) log.warn("物流同步中断，将自动重试，原因 {}", ex.getClass().getSimpleName());
            disconnected = true;
        }
    }
}
