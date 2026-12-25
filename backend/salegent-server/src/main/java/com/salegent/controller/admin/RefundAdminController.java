package com.salegent.controller.admin;

import com.salegent.interceptor.StaffOnly;
import static com.salegent.entity.Employee.Role.*;

import com.salegent.result.Result;
import com.salegent.service.RefundService;
import com.salegent.vo.RefundVO;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.web.bind.annotation.*;
import java.util.List;
import java.util.UUID;

@RestController
@RequestMapping("/api/admin/refunds")
@Profile("mysql")
@RequiredArgsConstructor
public class RefundAdminController {
    private final RefundService service;

    @StaffOnly({SUPPORT, WAREHOUSE})
    @GetMapping
    public Result<List<RefundVO>> list() {
        return Result.success(service.list(null));
    }

    @StaffOnly(WAREHOUSE)
    @PutMapping("/{order}/{id}/{decision:RECEIVE|RESHIP}")
    public Result<RefundVO> receive(@PathVariable UUID order, @PathVariable UUID id, @PathVariable RefundService.Decision decision) {
        return Result.success(service.review(order.toString(), id.toString(), decision));
    }

    @StaffOnly(SUPPORT)
    @PutMapping("/{order}/{id}/{decision:APPROVE|REJECT}")
    public Result<RefundVO> review(@PathVariable UUID order, @PathVariable UUID id,
                                   @PathVariable RefundService.Decision decision) {
        return Result.success(service.review(order.toString(), id.toString(), decision));
    }
}
