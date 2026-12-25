package com.salegent.controller.admin;

import com.salegent.interceptor.StaffOnly;
import com.salegent.entity.Employee.Role;
import com.salegent.dto.ProductTypeDTO;
import com.salegent.result.Result;
import com.salegent.service.impl.ProductTypeService;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.web.bind.annotation.*;

@RestController
@Profile("mysql")
@StaffOnly(Role.OPERATOR)
@RequiredArgsConstructor
public class ProductTypeController {
    private final ProductTypeService service;

    @PostMapping("/api/admin/product/types")
    public Result<Void> create(@RequestBody ProductTypeDTO type) {
        service.create(type);
        return Result.success(null);
    }
}
