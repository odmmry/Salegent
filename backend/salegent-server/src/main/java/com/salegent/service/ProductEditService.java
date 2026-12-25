package com.salegent.service;

import com.salegent.dto.ProductSaveDTO;
import org.springframework.web.multipart.MultipartFile;
import java.util.List;

public interface ProductEditService {
    /** 仅创建时允许传入新的款式编号。 */
    void save(ProductSaveDTO form, List<MultipartFile> files, boolean create);
}
