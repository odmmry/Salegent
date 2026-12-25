package com.salegent.controller.user;

import com.salegent.result.Result;
import com.salegent.service.CompatibilityService;
import com.salegent.vo.CompatibilityVO;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.tags.Tag;
import lombok.RequiredArgsConstructor;
import org.springframework.web.bind.annotation.*;

/** C 端软件兼容性核对接口，独立于商品浏览。 */
@RestController
@RequestMapping("/api/user/compatibility")
@Tag(name = "C端-软件兼容性核对")
@RequiredArgsConstructor
public class CompatibilityController {

    private final CompatibilityService compatibilityService;

    /**
     * @param skuId 电脑配置编号
     * @param lt 是否使用 LT 版
     */
    @GetMapping("/{skuId}/vba")
    @Operation(summary = "核对 VBA 兼容性")
    public Result<CompatibilityVO> checkVba(@PathVariable String skuId,
                                            @RequestParam(defaultValue = "false") boolean lt) {
        CompatibilityVO result = compatibilityService.checkVba(skuId, lt);
        return Result.success(result);
    }
}
