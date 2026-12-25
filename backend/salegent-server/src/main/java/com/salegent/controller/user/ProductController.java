package com.salegent.controller.user;

import com.salegent.result.Result;
import com.salegent.service.ProductService;
import com.salegent.vo.ComputerVO;
import com.salegent.vo.StorefrontVO;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.tags.Tag;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.web.bind.annotation.*;

import java.util.List;

/** C 端商品浏览接口。 */
@RestController("userProductController")
@RequestMapping("/api/user/product")
@Tag(name = "C端-商品浏览")
@RequiredArgsConstructor
@Slf4j
public class ProductController {

    private final ProductService productService;

    /** 查询首页使用的品类、筛选模板和商品列表。 */
    @GetMapping("/storefront")
    @Operation(summary = "查询商城首页")
    public Result<StorefrontVO> getStorefront() {
        log.debug("查询商城首页");
        StorefrontVO storefront = productService.getStorefront();
        return Result.success(storefront);
    }

    /** 查询所有电脑配置。 */
    @GetMapping("/computer/list")
    @Operation(summary = "查询电脑配置列表")
    public Result<List<ComputerVO>> listComputers() {
        List<ComputerVO> list = productService.listComputers();
        return Result.success(list);
    }
}
