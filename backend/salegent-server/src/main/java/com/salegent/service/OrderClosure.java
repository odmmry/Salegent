package com.salegent.service;

import java.io.IOException;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.ObjectReader;
import com.salegent.entity.OrderRow;
import com.salegent.mapper.OrderMapper;
import com.salegent.vo.OrderVO.Line;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Component;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.server.ResponseStatusException;

import java.io.UncheckedIOException;
import java.time.Instant;
import java.util.List;

import static org.springframework.http.HttpStatus.CONFLICT;

/** 普通取消、定时扫描与到期消息共用状态判断和预占释放。调用方必须先在本事务锁定同一订单。 */
@Component
@Profile("mysql")
public class OrderClosure {
    private final OrderMapper orders;
    private final ObjectReader items;

    public OrderClosure(OrderMapper orders, ObjectMapper json) {
        this.orders = orders;
        this.items = json.readerForListOf(Line.class);
    }

    @Transactional(propagation = Propagation.MANDATORY)
    public void closeLocked(OrderRow row, boolean timeout) {
        String orderId = row.getOrderId();
        if ("CLOSED".equals(row.getStatus())) return;
        if (!"PENDING_PAYMENT".equals(row.getStatus())) {
            if (timeout) return;
            throw new ResponseStatusException(CONFLICT, "付款核实中或已付款，无法直接取消");
        }
        boolean overdue = row.getDeadline() <= Instant.now().getEpochSecond();
        if (timeout && !overdue) return;
        String reason = overdue ? "TIMEOUT" : "CUSTOMER";
        if (orders.close(orderId, reason) != 1) throw new ResponseStatusException(CONFLICT, "当前订单无法取消");
        for (Line line : readItems(row)) {
            if (orders.release(line) != 1) throw new IllegalStateException("预占数据异常 " + orderId);
        }
        row.setStatus("CLOSED");
        row.setCloseReason(reason);
    }

    private List<Line> readItems(OrderRow row) {
        try {
            return items.readValue(row.getItems());
        } catch (IOException ex) {
            throw new UncheckedIOException(ex);
        }
    }
}
