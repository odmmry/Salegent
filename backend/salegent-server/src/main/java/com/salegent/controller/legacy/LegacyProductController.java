package com.salegent.controller.legacy;

import com.salegent.service.CompatibilityService;
import com.salegent.service.ProductService;
import com.salegent.vo.*;
import io.swagger.v3.oas.annotations.Hidden;
import lombok.RequiredArgsConstructor;
import org.springframework.web.bind.annotation.*;

import java.util.List;

/** 保留早期客户端的查询路径和成功响应格式。新页面统一使用 /api/user。 */
@Hidden
@RestController
@RequiredArgsConstructor
@RequestMapping("/api/products")
public class LegacyProductController {

    private final ProductService productService;
    private final CompatibilityService compatibilityService;

    @GetMapping
    public List<ComputerVO> list() {
        return productService.listComputers();
    }

    @GetMapping("/storefront")
    public StorefrontVO getStorefront() {
        return productService.getStorefront();
    }

    @GetMapping("/{skuId}/vba")
    public CompatibilityVO checkVba(@PathVariable String skuId,
                                    @RequestParam(defaultValue = "false") boolean lt) {
        return compatibilityService.checkVba(skuId, lt);
    }
}
