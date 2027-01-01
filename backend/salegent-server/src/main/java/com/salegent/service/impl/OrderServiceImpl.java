package com.salegent.service.impl;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.salegent.entity.OrderRow;
import com.salegent.client.TrackingClient;
import com.salegent.mapper.CartMapper;
import com.salegent.mapper.OrderMapper;
import com.salegent.mapper.ExpiryMapper;
import org.springframework.beans.factory.annotation.Value;
import com.salegent.service.CartService;
import com.salegent.service.OrderService;
import com.salegent.vo.CartVO;
import com.salegent.vo.OrderVO;
import com.salegent.vo.OrderVO.Line;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.server.ResponseStatusException;
import java.io.UncheckedIOException;
import java.time.Instant;
import java.util.*;
import static org.springframework.http.HttpStatus.*;

@Service
@Profile("mysql")
@RequiredArgsConstructor
public class OrderServiceImpl implements OrderService {
    private final OrderMapper orders;
    private final TrackingClient carrier;
    private final ExpiryMapper expiry;
    @Value("${salegent.rabbit.enabled:false}")
    private boolean queueEnabled;
    @Value("${salegent.order.payment-seconds:900}")
    private int paymentSeconds;
    private final CartMapper cartItems;
    private final CartService cart;
    private final ObjectMapper json;

    /** 只为当前可购买的整行生成确认单，按 SKU 排序，后续统一按该顺序获取锁。 */
    public OrderVO preview(long owner) {
        CartVO current = cart.list(owner);
        List<Line> items = current.items().stream().filter(item -> item.issue() == null)
                .map(this::snapshot).sorted(Comparator.comparing(Line::skuId)).toList();
        if (items.isEmpty()) throw new ResponseStatusException(CONFLICT, "购物车没有可购买的商品");
        OrderRow row = new OrderRow();
        row.setProposalId(UUID.randomUUID().toString());
        row.setCustomerId(owner);
        row.setExpiresAt(Instant.now().getEpochSecond() + 300);
        row.setTotalFen(current.totalFen());
        try {
            row.setItems(json.writeValueAsString(items));
        } catch (JsonProcessingException ex) {
            throw new UncheckedIOException(ex);
        }
        orders.saveProposal(row);
        return view(row);
    }

    private OrderRow lockOwned(long owner, String proposalId) {
        OrderRow row = orders.lockProposal(owner, proposalId);
        if (row == null) throw new ResponseStatusException(NOT_FOUND, "确认单不存在或已过期");
        return row;
    }

    /** 等待同一确认单上正在提交的事务结束。只读取快照或订单，不代替用户下单。 */
    @Override
    @Transactional(isolation = Isolation.READ_COMMITTED)
    public OrderVO lookup(long owner, String proposalId) {
        OrderRow row = lockOwned(owner, proposalId);
        OrderRow previous = orders.existing(proposalId);
        if (previous != null) return view(previous);
        checkExpiry(row, Instant.now().getEpochSecond());
        return view(row);
    }

    /** 和确认下单共用行锁。若提交先完成，放弃确认单绝不能变成取消订单。 */
    @Override
    @Transactional(isolation = Isolation.READ_COMMITTED)
    public void discard(long owner, String proposalId) {
        lockOwned(owner, proposalId);
        if (orders.discardProposal(owner, proposalId) != 1)
            throw new ResponseStatusException(CONFLICT, "订单已经生成，请重新核对结果。");
    }

    /** 同一确认单串行处理。重试优先返回原订单，包括已经关闭的订单。 */
    @Transactional(isolation = Isolation.READ_COMMITTED)
    public OrderVO confirm(long owner, String proposalId) {
        OrderRow row = lockOwned(owner, proposalId);
        OrderRow previous = orders.existing(proposalId);
        if (previous != null) return view(previous);
        // 已成交的重试仍取原单。失效的未成交请求不再排队争抢购物车和库存。
        checkExpiry(row, Instant.now().getEpochSecond());
        List<Line> lines = view(row).items();
        for (Line line : lines) {
            if (!Objects.equals(orders.lockQuantity(owner, line.skuId()), line.quantity())
                    || orders.lockListing(line.skuId()) == null) throw changed();
        }
        Map<String, CartVO.Item> latest = new HashMap<>();
        for (CartVO.Item item : cart.list(owner).items()) latest.put(item.skuId(), item);
        // 先核完整单。后面的商品已缺货时，避免给前面的热销商品加写锁后再回滚。
        for (Line line : lines) {
            CartVO.Item item = latest.get(line.skuId());
            if (item == null || !line.equals(snapshot(item))) throw changed();
            if (item.available() < line.quantity()) throw shortage();
            if (item.issue() != null) throw changed();
        }
        // 普通读只用于提前拒绝。预占仍以数据库条件更新为准，任一行失败回滚整单。
        for (Line line : lines) {
            if (orders.reserve(line) != 1) throw shortage();
            cartItems.remove(owner, line.skuId());
        }
        long now = Instant.now().getEpochSecond();
        checkExpiry(row, now);
        row.setOrderId(UUID.randomUUID().toString());
        row.setCreatedAt(now);
        row.setDeadline(now + paymentSeconds);
        row.setStatus("PENDING_PAYMENT");
        orders.insert(row);
        // 写入事件失败时下单、库存预占和购物车变更都会回滚。这里不连接消息服务器。
        if (queueEnabled) expiry.enqueue(row.getOrderId());
        return view(row);
    }

    public List<OrderVO> history(long owner) {
        return orders.history(owner).stream().map(this::view).toList();
    }

    /** 只有未受理支付或已明确拒付的待付款订单可以释放预占。 */
    @Transactional
    public OrderVO close(long owner, String orderId, boolean timeout) {
        OrderRow row = orders.lockOrder(owner, orderId);
        if (row == null) throw new ResponseStatusException(NOT_FOUND, "订单不存在");
        if ("CLOSED".equals(row.getStatus())) return view(row);
        if (!"PENDING_PAYMENT".equals(row.getStatus())) {
            if (timeout) return view(row);
            throw new ResponseStatusException(CONFLICT, "付款核实中或已付款，无法直接取消");
        }
        boolean overdue = row.getDeadline() <= Instant.now().getEpochSecond();
        if (timeout && !overdue) return view(row);
        String reason = overdue ? "TIMEOUT" : "CUSTOMER";
        if (orders.close(orderId, reason) != 1) throw new ResponseStatusException(CONFLICT, "当前订单无法取消");
        for (Line line : view(row).items()) {
            if (orders.release(line) != 1) throw new IllegalStateException("预占数据异常 " + orderId);
        }
        row.setStatus("CLOSED");
        row.setCloseReason(reason);
        return view(row);
    }

    private void checkExpiry(OrderRow row, long now) {
        if (now >= row.getExpiresAt()) throw new ResponseStatusException(CONFLICT, "确认单已过期，请重新结算");
    }

    private ResponseStatusException shortage() {
        return new ResponseStatusException(CONFLICT, "库存不足，请重新结算");
    }

    private ResponseStatusException changed() {
        return new ResponseStatusException(CONFLICT, "商品资料、数量、价格或库存已变动，请返回购物车重新结算");
    }

    private Line snapshot(CartVO.Item item) {
        return new Line(item.skuId(), item.name(), item.image(), item.specs(), item.quantity(), item.unitFen());
    }

    @Override
    public List<OrderVO> warehouse() {
        return orders.warehouse().stream().map(this::view).toList();
    }

    /** 请求指明目标节点。对已执行的节点重试只返回当前结果，不会推进到下一步。 */
    @Override
    @Transactional
    public OrderVO advance(String id, Stage target) {
        OrderRow row = orders.lockShipment(id);
        if (row == null) throw new ResponseStatusException(NOT_FOUND, "订单不存在");
        if (target == Stage.PAID || row.getTransactionId() == null)
            throw new ResponseStatusException(CONFLICT, "订单不满足发货条件");
        List<Stage> route = List.of(Stage.values());
        int current = route.stream().map(Stage::name).toList().indexOf(row.getStatus());
        if (current < 0) throw new ResponseStatusException(CONFLICT, "当前订单不能发货");
        if (current >= route.indexOf(target)) return view(row);
        if (target == Stage.IN_TRANSIT || target == Stage.DELIVERED)
            throw new ResponseStatusException(CONFLICT, "需等待承运方回执");
        if (route.get(current + 1) != target || orders.advance(id, row.getStatus(), target.name()) != 1)
            throw new ResponseStatusException(CONFLICT, "请刷新订单并按顺序操作");

        if (target == Stage.SHIPPING) {
            orders.pack(id);
        } else {
            String tracking = null;
            if (target == Stage.SHIPPED) {
                for (Line line : view(row).items()) {
                    if (orders.dispatch(line) != 1)
                        throw new ResponseStatusException(CONFLICT, "库存预占异常，整单出库已撤销");
                }
                tracking = "SIM-" + UUID.randomUUID().toString().replace("-", "").toUpperCase(Locale.ROOT);
            }
            if (orders.track(id, target.name(), tracking) != 1)
                throw new ResponseStatusException(CONFLICT, "缺少包裹记录，无法更新物流");
        }
        return view(orders.lockShipment(id));
    }

    /** 同步只填缺失的里程碑。晚到的运输记录不撤销签收，更不能覆盖已完成或售后状态。 */
    @Override
    @Transactional
    public OrderVO applyTracking(TrackingClient.Snapshot track) {
        String id = orders.orderByTracking(track.trackingNo());
        OrderRow row = id == null ? null : orders.lockShipment(id);
        if (row == null || !track.trackingNo().equals(row.getTrackingNo())
                || !Objects.equals(row.getShippedAt(), track.shippedAt()) || row.getTransactionId() == null)
            throw new ResponseStatusException(CONFLICT, "运单无法匹配发货记录");
        Long transit = mergeTime(row.getTransitAt(), track.transitAt());
        Long delivery = mergeTime(row.getDeliveredAt(), track.deliveredAt());
        long now = Instant.now().getEpochSecond();
        if (track.revision() < 1 || track.transitAt() == null && track.deliveredAt() == null
                || transit != null && (transit < track.shippedAt() || transit > now)
                || delivery != null && (delivery < track.shippedAt() || delivery > now)
                || transit != null && delivery != null && transit > delivery)
            throw new ResponseStatusException(CONFLICT, "物流节点时间异常");
        if (Objects.equals(row.getDeliveredAt(), delivery) && Objects.equals(row.getTransitAt(), transit))
            return view(row);
        if (row.getDeliveredAt() == null) {
            String next = delivery == null ? "IN_TRANSIT" : "DELIVERED";
            if (!Set.of("SHIPPED", "IN_TRANSIT").contains(row.getStatus())
                    || orders.advance(id, row.getStatus(), next) != 1)
                throw new ResponseStatusException(CONFLICT, "订单状态不允许同步");
        }
        if (orders.fillEvents(id, transit, delivery) != 1)
            throw new ResponseStatusException(CONFLICT, "缺少对应的包裹");
        return view(orders.lockShipment(id));
    }

    private Long mergeTime(Long current, Long incoming) {
        if (current != null && incoming != null && !current.equals(incoming))
            throw new ResponseStatusException(CONFLICT, "已确认的物流时间不可覆盖");
        return current == null ? incoming : current;
    }

    private List<OrderVO.Event> events(OrderRow row) {
        List<OrderVO.Event> events = new ArrayList<>();
        if (row.getPackingAt() != null) events.add(new OrderVO.Event("SHIPPING", row.getPackingAt()));
        if (row.getShippedAt() != null) events.add(new OrderVO.Event("SHIPPED", row.getShippedAt()));
        if (row.getTransitAt() != null) events.add(new OrderVO.Event("IN_TRANSIT", row.getTransitAt()));
        if (row.getDeliveredAt() != null) events.add(new OrderVO.Event("DELIVERED", row.getDeliveredAt()));
        if (row.getCompletedAt() != null) events.add(new OrderVO.Event("COMPLETED", row.getCompletedAt()));
        return events;
    }

    private OrderVO view(OrderRow row) {
        try {
            List<Line> lines = json.readValue(row.getItems(), new TypeReference<>() {});
            return new OrderVO(row.getProposalId(), row.getExpiresAt(), row.getOrderId(), row.getStatus(),
                    row.getCreatedAt(), row.getDeadline(), row.getCloseReason(), row.getTransactionId(), row.isHadFailure(), row.getTotalFen(), lines, row.getTrackingNo(), events(row),
                    row.getTrackingNo() != null && row.getDeliveredAt() == null && carrier.delayed(row.getTrackingNo()));
        } catch (JsonProcessingException ex) {
            throw new UncheckedIOException(ex);
        }
    }
}
