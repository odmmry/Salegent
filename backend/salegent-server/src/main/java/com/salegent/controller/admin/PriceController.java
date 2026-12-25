package com.salegent.controller.admin;

import com.salegent.interceptor.StaffOnly;
import static com.salegent.entity.Employee.Role.*;

import com.salegent.dto.PriceUpdateDTO;
import com.salegent.result.Result;
import com.salegent.service.PriceService;
import com.salegent.vo.PriceVO;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.tags.Tag;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.web.bind.annotation.*;

import java.util.List;

/** 本地管理端价格维护，仅在 MySQL 模式启用。 */
@StaffOnly(OPERATOR)
@RestController
@Profile("mysql")
@RequestMapping("/api/admin/price")
@Tag(name = "管理端-商品售价")
@RequiredArgsConstructor
public class PriceController {
    private final PriceService priceService;

    @GetMapping("/list")
    @Operation(summary = "查询在售配置报价")
    public Result<List<PriceVO>> list() {
        return Result.success(priceService.list());
    }

    @PutMapping("/{skuId}")
    @Operation(summary = "按报价版本修改商品售价")
    public Result<PriceVO> update(@PathVariable String skuId, @RequestBody PriceUpdateDTO dto) {
        return Result.success(priceService.updatePrice(skuId, dto));
    }
}
