package com.salegent.controller.user;

import com.salegent.result.Result;
import com.salegent.service.CartService;
import com.salegent.vo.CartVO;
import com.salegent.vo.CustomerVO;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.web.bind.annotation.*;

/** 所有购物车请求共享身份校验，顾客编号只取自验签通过的 JWT。 */
@RestController
@RequestMapping("/api/user/cart")
@Profile("mysql")
@RequiredArgsConstructor
public class CartController {
    private final CartService cart;

    @GetMapping
    public Result<CartVO> list(@ModelAttribute(value = "owner", binding = false) CustomerVO owner) {
        return Result.success(cart.list(owner.id()));
    }

    @PostMapping(value = "/{skuId}", consumes = "application/json")
    public Result<CartVO> add(@ModelAttribute(value = "owner", binding = false) CustomerVO owner, @PathVariable String skuId,
                              @RequestParam(required = false) Long expectedUnitFen,
                              @RequestParam(required = false) Integer expectedContentVersion,
                              @RequestHeader(value = "Idempotency-Key", required = false) String key) {
        return Result.success(cart.add(owner.id(), skuId, expectedUnitFen, expectedContentVersion, key));
    }

    @PatchMapping(value = "/{skuId}", consumes = "application/json")
    public Result<CartVO> subtract(@ModelAttribute(value = "owner", binding = false) CustomerVO owner, @PathVariable String skuId) {
        return Result.success(cart.subtract(owner.id(), skuId));
    }

    @DeleteMapping("/{skuId}")
    public Result<CartVO> remove(@ModelAttribute(value = "owner", binding = false) CustomerVO owner, @PathVariable String skuId) {
        return Result.success(cart.remove(owner.id(), skuId));
    }
}
