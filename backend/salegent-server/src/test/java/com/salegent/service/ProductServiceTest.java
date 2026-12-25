package com.salegent.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.salegent.exception.ProductNotFoundException;
import com.salegent.mapper.impl.FileProductMapper;
import com.salegent.vo.VariantVO;
import com.salegent.service.impl.ProductServiceImpl;
import java.io.IOException;
import java.nio.file.*;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import static org.junit.jupiter.api.Assertions.*;

class ProductServiceTest {
    @TempDir Path dir;

    @Test
    void mergesBySkuAndIncludesShipping() throws IOException {
        write("X,100,20,2,1");
        ProductService catalog = load();
        VariantVO item = catalog.getStorefront().getGroups().getFirst().getVariants().getFirst();
        assertEquals(java.util.Map.of("size","42"), item.getAttributes());
        assertThrows(ProductNotFoundException.class, () -> catalog.getComputerById("X"));
        assertEquals(120, item.getTotalFen());
        assertEquals(1, item.getAvailable());
    }

    @Test
    void rejectsInconsistentOffers() throws IOException {
        for (String invalid : new String[]{"Y,1,0,1,0", "X,1,0,1,2", "X,1,0,1,0\nX,2,0,1,0"}) {
            write(invalid);
            assertThrows(IllegalArgumentException.class, this::load);
        }
    }

    private ProductService load() throws IOException {
        ProductServiceImpl service = new ProductServiceImpl(new FileProductMapper(dir, new ObjectMapper()));
        service.loadCatalog();
        return service;
    }

    private void write(String offers) throws IOException {
        Files.writeString(dir.resolve("store.json"), """
            {"categories":[{"id":"wearable","label":"智能手表","template":"watch"}],
             "templates":{"watch":{"fields":[{"key":"size","label":"表径","unit":"mm","filterable":true}]}},
             "models":[{"id":"W","name":"测试手表","brand":"Demo","category":"wearable","images":[]}]}
            """);
        Files.writeString(dir.resolve("catalog.csv"),
            "sku_id,spu_id,size,private_note\nX,W,42,hidden");
        Files.writeString(dir.resolve("offers.csv"),
            "sku_id,price_fen,shipping_fen,on_hand,reserved\n" + offers);
    }
}
