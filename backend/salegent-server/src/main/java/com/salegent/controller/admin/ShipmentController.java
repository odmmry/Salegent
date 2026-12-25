package com.salegent.controller.admin;

import com.salegent.interceptor.StaffOnly;
import static com.salegent.entity.Employee.Role.*;

import com.salegent.result.Result;
import com.salegent.service.OrderService;
import com.salegent.service.TrackingService;
import com.salegent.vo.OrderVO;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.web.bind.annotation.*;
import java.util.List;
import java.util.UUID;

/** 本地仓库工作台。物流节点由管理员模拟，顾客接口只能查看本人订单。 */
@StaffOnly(WAREHOUSE)
@RestController
@Profile("mysql")
@RequiredArgsConstructor
@RequestMapping("/api/admin/shipments")
public class ShipmentController {
    private final OrderService orders;
    private final TrackingService tracking;

    @GetMapping
    public Result<List<OrderVO>> list() {
        return Result.success(orders.warehouse());
    }

    @PutMapping("/{id}/{target}")
    public Result<OrderVO> advance(@PathVariable UUID id, @PathVariable OrderService.Stage target) {
        if (target == OrderService.Stage.IN_TRANSIT || target == OrderService.Stage.DELIVERED)
            return Result.success(tracking.simulate(id.toString(), target));
        return Result.success(orders.advance(id.toString(), target));
    }
}
