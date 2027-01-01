package com.salegent.service;

import com.salegent.vo.OrderVO;
import java.util.List;

public interface OrderService {
    enum Stage { PAID, SHIPPING, SHIPPED, IN_TRANSIT, DELIVERED, COMPLETED }
    List<OrderVO> warehouse();
    OrderVO applyTracking(com.salegent.client.TrackingClient.Snapshot track);
    OrderVO advance(String id, Stage target);
    OrderVO preview(long owner);
    OrderVO lookup(long owner, String proposalId);
    void discard(long owner, String proposalId);
    OrderVO confirm(long owner, String proposalId);
    List<OrderVO> history(long owner);
    OrderVO close(long owner, String orderId, boolean timeout);
}
