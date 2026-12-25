package com.salegent.controller.admin;

import com.salegent.interceptor.StaffOnly;
import static com.salegent.entity.Employee.Role.*;

import com.salegent.dto.ListingDTO;
import com.salegent.result.Result;
import com.salegent.service.ListingService;
import com.salegent.service.ProductService;
import com.salegent.vo.StorefrontVO;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.tags.Tag;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.web.bind.annotation.*;

@StaffOnly(OPERATOR)
@RestController
@Profile("mysql")
@RequestMapping("/api/admin/listing")
@RequiredArgsConstructor
@Tag(name = "管理端-商品上下架")
public class ListingController {

    private final ListingService listingService;
    private final ProductService productService;

    @GetMapping("/catalog")
    @Operation(summary = "查看含已下架配置的完整目录")
    public Result<StorefrontVO> catalog() {
        return Result.success(productService.getAdminCatalog());
    }

    @PutMapping("/{type}/{id}")
    @Operation(summary = "按版本切换整款或单个配置的上下架状态")
    public Result<Void> change(@PathVariable ListingService.Target type, @PathVariable String id,
                               @RequestBody ListingDTO request) {
        listingService.change(type, id, request);
        return Result.success(null);
    }
}
