package com.salegent.controller.user;

import com.salegent.dto.RefundDTO;
import com.salegent.result.Result;
import com.salegent.service.RefundService;
import com.salegent.vo.CustomerVO;
import com.salegent.vo.RefundVO;
import com.salegent.vo.RefundOptionsVO;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.web.bind.annotation.*;
import java.util.List;
import java.util.UUID;

@RestController
@RequestMapping("/api/user/refunds")
@Profile("mysql")
@RequiredArgsConstructor
public class RefundController {
    private final RefundService service;

    @GetMapping("/{order}/options")
    public Result<RefundOptionsVO> options(@ModelAttribute(value="owner", binding=false) CustomerVO owner,
                                            @PathVariable UUID order) {
        return Result.success(service.options(owner.id(), order.toString()));
    }

    @GetMapping
    public Result<List<RefundVO>> list(@ModelAttribute(value="owner", binding=false) CustomerVO owner) {
        return Result.success(service.list(owner.id()));
    }

    @PostMapping(value="/{order}", consumes="application/json")
    public Result<RefundVO> apply(@ModelAttribute(value="owner", binding=false) CustomerVO owner,
                                  @PathVariable UUID order, @RequestBody RefundDTO dto) {
        return Result.success(service.apply(owner.id(), order.toString(), dto));
    }

    @PostMapping(value="/{order}/{id}/{action:confirm|withdraw}", consumes="application/json")
    public Result<RefundVO> exchange(@ModelAttribute(value="owner", binding=false) CustomerVO owner,
                                     @PathVariable UUID order, @PathVariable UUID id, @PathVariable String action) {
        return Result.success(service.exchangeAction(owner.id(), order.toString(), id.toString(), action.equals("confirm")));
    }

    @PostMapping(value="/{order}/{id}/return", consumes="application/json")
    public Result<RefundVO> sendBack(@ModelAttribute(value="owner", binding=false) CustomerVO owner,
                                     @PathVariable UUID order, @PathVariable UUID id) {
        return Result.success(service.sendBack(owner.id(), order.toString(), id.toString()));
    }
}
