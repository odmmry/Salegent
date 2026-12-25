package com.salegent.controller.user;

import com.salegent.mapper.ProductEditMapper;
import com.salegent.entity.ProductImage;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.http.*;
import org.springframework.web.bind.annotation.*;
import java.util.UUID;
import java.time.Duration;

/** 商品图使用不可变地址，换图时生成新地址。 */
@RestController
@Profile("mysql")
@RequiredArgsConstructor
public class ProductImageController {
    private final ProductEditMapper mapper;

    @GetMapping("/api/media/products/{id}")
    public ResponseEntity<byte[]> image(@PathVariable UUID id) {
        ProductImage image = mapper.getImage(id.toString());
        if (image == null) return ResponseEntity.notFound().build();
        return ResponseEntity.ok().contentType(MediaType.parseMediaType(image.getMimeType()))
                .header("X-Content-Type-Options", "nosniff")
                .cacheControl(CacheControl.maxAge(Duration.ofDays(7)))
                .body(image.getContent());
    }
}
