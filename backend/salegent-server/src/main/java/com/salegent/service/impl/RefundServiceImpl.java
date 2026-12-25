package com.salegent.service.impl;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.salegent.dto.RefundDTO;
import com.salegent.entity.OrderRow;
import com.salegent.entity.Refund;
import com.salegent.mapper.OrderMapper;
import com.salegent.mapper.RefundMapper;
import com.salegent.service.RefundService;
import com.salegent.vo.OrderVO.Line;
import com.salegent.vo.RefundVO;
import com.salegent.vo.RefundOptionsVO;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.server.ResponseStatusException;
import java.util.*;
import static org.springframework.http.HttpStatus.*;

/** 所有售后写操作先锁订单，与仓库打包互斥。事务中只处理本地数据。 */
@Service
@Profile("mysql")
@RequiredArgsConstructor
public class RefundServiceImpl implements RefundService {
    private final OrderMapper orders;
    private final RefundMapper refunds;
    private final ObjectMapper json;

    public List<RefundVO> list(Long owner) {
        return refunds.list(owner, null).stream().map(RefundVO::new).toList();
    }

    private OrderRow owned(long owner, String id) {
        OrderRow row = orders.lockOrder(owner, id);
        if (row == null) throw new ResponseStatusException(NOT_FOUND, "订单不存在");
        return row;
    }

    private Line[] lines(OrderRow row) {
        try {
            return json.readValue(row.getItems(), Line[].class);
        } catch (JsonProcessingException ex) {
            throw new IllegalStateException("订单快照异常", ex);
        }
    }

    /** 顾客查询不锁单。提交时在原有订单锁内重新计算，不信任试算时的金额和数量。 */
    @Transactional(readOnly = true)
    public RefundOptionsVO options(long owner, String order) {
        OrderRow row = orders.findOwned(owner, order);
        if (row == null) throw new ResponseStatusException(NOT_FOUND, "订单不存在");
        return calculate(row, refunds.list(owner, order));
    }

    private RefundOptionsVO calculate(OrderRow row, List<Refund> cases) {
        String status = row.getStatus();
        String order = row.getOrderId();
        boolean paid = "PAID".equals(status);
        boolean received = Set.of("DELIVERED", "COMPLETED").contains(status);
        if (!paid && !received) return new RefundOptionsVO(order, status, "NONE", 0, List.of());
        if (!refunds.paymentMatches(order)) return new RefundOptionsVO(order, status, "UNVERIFIED", 0, List.of());

        long used = cases.stream().filter(r -> !r.isExchange() && !"REJECTED".equals(r.getStatus())).mapToLong(Refund::getAmountFen).sum();
        long balance = row.getTotalFen() - used;
        List<RefundOptionsVO.Item> items = new ArrayList<>();
        for (Line line : lines(row)) {
            int remaining = line.quantity(), exchanged = 0;
            boolean processing = false;
            for (Refund r : cases) {
                if (!line.skuId().equals(r.getSkuId()) || "REJECTED".equals(r.getStatus())) continue;
                if ("REFUNDED".equals(r.getStatus())) remaining -= r.getQuantity();
                else if ("EXCHANGED".equals(r.getStatus())) exchanged += r.getQuantity();
                else processing = true;
            }
            int limit = received && !processing && line.unitFen() > 0
                    ? (int) Math.max(0, Math.min(remaining, balance / line.unitFen())) : 0;
            items.add(new RefundOptionsVO.Item(line.skuId(), line.name(), line.specs(), line.unitFen(),
                    line.quantity(), limit, processing, Math.max(0, limit - exchanged)));
        }
        if (paid && used == 0 && balance > 0) return new RefundOptionsVO(order, status, "WHOLE", balance, items);
        String mode = items.stream().anyMatch(item -> item.returnable() > 0) ? "RETURN" : "NONE";
        return new RefundOptionsVO(order, status, mode, 0, items);
    }

    /** 使用下单快照计价。已退款及处理中都占用数量和金额，驳回后释放。 */
    @Transactional
    public RefundVO apply(long owner, String order, RefundDTO dto) {
        OrderRow row = owned(owner, order);
        if (dto.requestId() == null || dto.reason() == null || dto.reason().isBlank() || dto.reason().length() > 200)
            throw new ResponseStatusException(BAD_REQUEST, "请填写 1 至 200 字售后原因");
        List<Refund> cases = refunds.list(owner, order);
        String request = dto.requestId().toString();
        for (Refund old : cases) {
            if (!request.equals(old.getRequestId())) continue;
            if (old.isExchange() != dto.exchange() || !Objects.equals(dto.skuId(), old.getSkuId()) || dto.quantity() != old.getQuantity()
                    || !dto.reason().strip().equals(old.getReason())) throw conflict("请求编号已用于另一份申请");
            return new RefundVO(old);
        }
        boolean whole = dto.skuId() == null;
        if (dto.exchange() && whole) throw conflict("换货必须指定已签收商品");
        RefundOptionsVO options = calculate(row, cases);
        if ("UNVERIFIED".equals(options.mode())) throw conflict("未找到匹配的成功支付记录");
        long amount;
        if (whole) {
            if (!"WHOLE".equals(options.mode()) || dto.quantity() != 0)
                throw conflict("当前无法整单退款，请刷新订单");
            amount = options.wholeFen();
        } else {
            if (!Set.of("DELIVERED", "COMPLETED").contains(row.getStatus()))
                throw conflict("签收后才能申请退货");
            var item = options.items().stream().filter(i -> i.skuId().equals(dto.skuId()))
                    .findFirst().orElseThrow(() -> conflict("商品不属于该订单"));
            if (item.processing()) throw conflict("该商品已有进行中的售后");
            if (dto.quantity() < 1 || dto.quantity() > item.returnable()) throw conflict("退货数量超出可退范围");
            if (dto.exchange() && dto.quantity() > item.exchangeable())
                throw conflict("数量超过可换范围，每件商品仅换一次");
            amount = Math.multiplyExact(item.unitFen(), dto.quantity());
        }
        Refund r = new Refund();
        r.setRefundId(UUID.randomUUID().toString());
        r.setOrderId(order);
        r.setRequestId(request);
        r.setReason(dto.reason().strip());
        r.setSkuId(dto.skuId());
        r.setQuantity(dto.quantity());
        r.setAmountFen(amount);
        r.setStatus("REVIEW");
        if (refunds.insert(r) != 1) throw conflict("未找到匹配的成功支付记录");
        if (dto.exchange()) {
            r.setExchange(true);
            if (refunds.addExchange(r) != 1) throw conflict("换货登记失败");
        }
        if (whole) move(row, "AFTER_SALE");
        return new RefundVO(r);
    }

    private Refund find(String order, String id) {
        return refunds.list(null, order).stream().filter(r -> id.equals(r.getRefundId()))
                .findFirst().orElseThrow(() -> new ResponseStatusException(NOT_FOUND, "售后单不存在"));
    }

    @Transactional
    public RefundVO sendBack(long owner, String order, String id) {
        owned(owner, order);
        Refund r = find(order, id);
        if (r.getReturnNo() != null) return new RefundVO(r);
        if (!"WAIT_RETURN".equals(r.getStatus())) throw conflict("当前不能寄回");
        r.setReturnNo("RET-" + UUID.randomUUID());
        return change(r, "RETURNING");
    }

    /** 验收通过表示商品可再次销售，回库与创建待退款任务同时提交。 */
    @Transactional
    public RefundVO review(String order, String id, Decision decision) {
        OrderRow row = orders.lockShipment(order);
        Refund r = find(order, id);
        if (r.isExchange()) return reviewExchange(r, decision);
        if (decision == Decision.RESHIP) throw conflict("仅换货单可补发");
        boolean whole = r.getSkuId() == null;
        if (decision == Decision.RECEIVE) {
            if (r.getReturnNo() == null) throw conflict("没有寄回记录");
            if ("RETURNING".equals(r.getStatus())) {
                if (refunds.restock(r) != 1) throw conflict("入库失败");
                return change(r, "REFUNDING");
            }
        } else if ("REVIEW".equals(r.getStatus())) {
            if (decision == Decision.APPROVE) return change(r, whole ? "REFUNDING" : "WAIT_RETURN");
            if (whole) move(row, "PAID");
            return change(r, "REJECTED");
        } else if ((decision == Decision.REJECT) != "REJECTED".equals(r.getStatus())) {
            throw conflict("审核结果已确定");
        }
        return new RefundVO(r);
    }

    /** 主订单锁串行化退换和补发。库存、隔离台账和补发单号与售后状态同事务落库。 */
    private RefundVO reviewExchange(Refund r, Decision decision) {
        String state = r.getStatus();
        switch (decision) {
            case APPROVE -> {
                if ("REJECTED".equals(state)) throw conflict("申请已结束");
                if ("REVIEW".equals(state)) {
                    if (refunds.reserveNew(r) != 1) throw conflict("替换库存不足，请补货后重试或驳回");
                    return change(r, "WAIT_RETURN");
                }
            }
            case REJECT -> {
                if ("REVIEW".equals(state)) return change(r, "REJECTED");
                if (!"REJECTED".equals(state)) throw conflict("审核结果已确定");
            }
            case RECEIVE -> {
                if (r.getReturnNo() == null) throw conflict("没有寄回记录");
                if ("RETURNING".equals(state)) {
                    if (refunds.isolate(r) != 1) throw conflict("旧件登记失败");
                    return change(r, "WAIT_RESHIP");
                }
            }
            case RESHIP -> {
                if (r.getReplacementNo() != null) return new RefundVO(r);
                if (!"WAIT_RESHIP".equals(state)) throw conflict("验收后才能补发");
                r.setReplacementNo("EX-" + UUID.randomUUID());
                if (refunds.dispatch(r) != 1 || refunds.track(r) != 1) throw conflict("补发出库失败");
                return change(r, "RESHIPPED");
            }
        }
        return new RefundVO(r);
    }

    @Transactional
    public RefundVO exchangeAction(long owner, String order, String id, boolean confirm) {
        owned(owner, order);
        Refund r = find(order, id);
        if (!r.isExchange()) throw conflict("仅适用于换货");
        if (confirm) {
            if ("EXCHANGED".equals(r.getStatus())) return new RefundVO(r);
            if (!"RESHIPPED".equals(r.getStatus()) || refunds.complete(r) != 1)
                throw conflict("补发后才能签收");
            return change(r, "EXCHANGED");
        }
        if ("REJECTED".equals(r.getStatus())) return new RefundVO(r);
        if (!Set.of("REVIEW","WAIT_RETURN").contains(r.getStatus())) throw conflict("已寄回，不能撤销");
        if ("WAIT_RETURN".equals(r.getStatus()) && refunds.releaseNew(r) != 1)
            throw conflict("释放换货库存失败");
        return change(r, "REJECTED");
    }

    /** 只有已核实的网关回执才能结清。重复回执不会再次释放预占。 */
    @Transactional
    public void settle(String order, String id, String receipt) {
        OrderRow row = orders.lockShipment(order);
        Refund r = find(order, id);
        if (!"REFUNDING".equals(r.getStatus())) return;
        r.setReceipt(receipt);
        change(r, "REFUNDED");
        if (r.getSkuId() == null) {
            if (!"AFTER_SALE".equals(row.getStatus())) throw conflict("订单状态异常");
            for (Line line : lines(row)) if (orders.release(line) != 1) throw conflict("库存预占异常");
        }
        long paidBack = refunds.list(null, order).stream().filter(c -> "REFUNDED".equals(c.getStatus()))
                .mapToLong(Refund::getAmountFen).sum();
        if (paidBack == row.getTotalFen()) move(row, "REFUNDED");
    }

    private void move(OrderRow row, String target) {
        if (orders.advance(row.getOrderId(), row.getStatus(), target) != 1) throw conflict("订单已变更");
    }

    private RefundVO change(Refund r, String status) {
        r.setStatus(status);
        if (refunds.change(r) != 1) throw conflict("售后状态更新失败");
        return new RefundVO(r);
    }

    private ResponseStatusException conflict(String msg) {
        return new ResponseStatusException(CONFLICT, msg);
    }
}
