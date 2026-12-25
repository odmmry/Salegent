package com.salegent.controller.admin;

import com.salegent.entity.Employee;
import com.salegent.entity.PaymentInquiry;
import com.salegent.interceptor.StaffOnly;
import com.salegent.result.Result;
import com.salegent.service.PaymentInquiryService;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.web.bind.annotation.*;
import java.util.List;
import java.util.UUID;

@StaffOnly(Employee.Role.SUPPORT)
@RestController
@RequestMapping("/api/admin/payment-inquiries")
@Profile("mysql")
@RequiredArgsConstructor
public class PaymentInquiryAdminController {
    private final PaymentInquiryService service;
    public record Reply(String text) {}

    @GetMapping
    public Result<List<PaymentInquiry>> list() {
        return Result.success(service.list());
    }

    @PutMapping("/{ticket}")
    public Result<Boolean> reply(@PathVariable UUID ticket, @RequestBody Reply reply,
                                 @RequestAttribute("employee") Employee staff) {
        service.reply(ticket.toString(), reply.text(), staff.getId());
        return Result.success(true);
    }
}
