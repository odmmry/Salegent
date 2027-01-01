package com.salegent.controller.user;

import com.salegent.result.Result;
import com.salegent.service.OrderService;
import com.salegent.service.PaymentService;
import com.salegent.service.PaymentInquiryService;
import com.salegent.vo.PaymentReviewVO;
import com.salegent.dto.PaymentDTO;
import com.salegent.vo.CustomerVO;
import com.salegent.vo.OrderVO;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.web.bind.annotation.*;
import java.util.List;
import java.util.UUID;

/** 确认接口只接收确认单编号，价格和数量由后端查询并核对。 */
@RestController
@RequestMapping("/api/user/orders")
@Profile("mysql")
@RequiredArgsConstructor
public class OrderController {
    private final OrderService orders;
    private final PaymentService payments;
    private final PaymentInquiryService inquiries;

    @GetMapping("/{id}/payment-records")
    public Result<PaymentReviewVO> records(@ModelAttribute(value="owner", binding=false) CustomerVO owner,
                                            @PathVariable UUID id, @RequestParam(defaultValue="false") boolean verify) {
        return Result.success(inquiries.review(owner.id(), id.toString(), verify));
    }

    @PostMapping(value="/{id}/payment-inquiry", consumes="application/json")
    public Result<PaymentReviewVO.Ticket> inquire(@ModelAttribute(value="owner", binding=false) CustomerVO owner,
                                                  @PathVariable UUID id) {
        return Result.success(inquiries.open(owner.id(), id.toString()));
    }

    @PostMapping(value = "/{id}/payments", consumes = "application/json")
    public Result<String> pay(@ModelAttribute(value="owner", binding=false) CustomerVO owner,
                              @PathVariable UUID id, @RequestBody PaymentDTO request) {
        return Result.success(payments.submit(owner.id(), id.toString(), request));
    }

    @PostMapping(value = "/preview", consumes = "application/json")
    public Result<OrderVO> preview(@ModelAttribute(value="owner", binding=false) CustomerVO owner) {
        return Result.success(orders.preview(owner.id()));
    }

    @PostMapping(value = "/confirm/{id}", consumes = "application/json")
    public Result<OrderVO> confirm(@ModelAttribute(value="owner", binding=false) CustomerVO owner, @PathVariable UUID id) {
        return Result.success(orders.confirm(owner.id(), id.toString()));
    }

    @GetMapping("/proposals/{id}")
    public Result<OrderVO> lookup(@ModelAttribute(value="owner", binding=false) CustomerVO owner, @PathVariable UUID id) {
        return Result.success(orders.lookup(owner.id(), id.toString()));
    }

    @DeleteMapping("/proposals/{id}")
    public Result<Void> discard(@ModelAttribute(value="owner", binding=false) CustomerVO owner, @PathVariable UUID id) {
        orders.discard(owner.id(), id.toString());
        return Result.success(null);
    }

    @GetMapping
    public Result<List<OrderVO>> history(@ModelAttribute(value="owner", binding=false) CustomerVO owner) {
        return Result.success(orders.history(owner.id()));
    }

    @PostMapping(value = "/{id}/cancel", consumes = "application/json")
    public Result<OrderVO> cancel(@ModelAttribute(value="owner", binding=false) CustomerVO owner, @PathVariable UUID id) {
        return Result.success(orders.close(owner.id(), id.toString(), false));
    }
}
