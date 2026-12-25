package com.salegent.controller.admin;

import com.salegent.interceptor.StaffOnly;
import static com.salegent.entity.Employee.Role.*;

import com.salegent.dto.ProductSaveDTO;
import com.salegent.result.Result;
import com.salegent.service.ProductEditService;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.multipart.MultipartFile;
import java.util.List;

/** 每次提交包含整款商品的资料和本次新增的图片。 */
@StaffOnly(OPERATOR)
@RestController("adminProductController")
@RequestMapping("/api/admin/product")
@Profile("mysql")
@RequiredArgsConstructor
public class ProductController {
    private final ProductEditService service;

    @PostMapping
    public Result<Void> create(@RequestPart("product") ProductSaveDTO form,
            @RequestPart(value = "files", required = false) List<MultipartFile> files) {
        service.save(form, files == null ? List.of() : files, true);
        return Result.success(null);
    }

    @PutMapping
    public Result<Void> update(@RequestPart("product") ProductSaveDTO form,
            @RequestPart(value = "files", required = false) List<MultipartFile> files) {
        service.save(form, files == null ? List.of() : files, false);
        return Result.success(null);
    }
}
