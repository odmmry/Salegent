package com.salegent.controller;

import com.salegent.mapper.PriceMapper;
import com.salegent.vo.PriceVO;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.ResultActions;
import org.springframework.transaction.annotation.Transactional;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

/** 在可回滚事务内验证两层开关、访问权限及状态历史。 */
@SpringBootTest
@AutoConfigureMockMvc
@Transactional
class ListingAdminIT {
    @Autowired private MockMvc mvc;
    @Autowired private PriceMapper mapper;
    @Autowired private JdbcTemplate jdbc;
    @Autowired private com.salegent.service.EmployeeService employees;
    @Autowired private com.salegent.mapper.EmployeeMapper staff;
    private String token;

    @org.junit.jupiter.api.BeforeEach
    void login() {
        token = com.salegent.service.StaffFixture.token(employees, staff);
    }

    private ResultActions change(String path, int state, int version) throws Exception {
        return mvc.perform(put("/api/admin/listing/" + path)
                .header("Authorization", "Bearer " + token).contentType("application/json")
                .content("{\"status\":" + state + ",\"version\":" + version + "}"));
    }

    @Test
    void restoresOnlyEnabledConfigurations() throws Exception {
        PriceVO before = mapper.getById("SP-AIR13-1");
        int skuVersion = before.getSkuVersion();
        int spuVersion = before.getSpuVersion();
        change("SKU/SP-AIR13-1", 0, skuVersion).andExpect(status().isOk());
        change("SPU/AIR13", 0, spuVersion).andExpect(status().isOk());
        mvc.perform(get("/api/user/product/storefront"))
                .andExpect(jsonPath("$.data.groups[?(@.model.id == 'AIR13')]").isEmpty());
        mvc.perform(get("/api/products/SP-AIR13-2/vba")).andExpect(status().isNotFound());
        mvc.perform(get("/api/admin/listing/catalog").header("Authorization", "Bearer " + token))
                .andExpect(jsonPath("$.data.groups[0].variants.length()").value(3));
        change("SPU/AIR13", 1, spuVersion + 1).andExpect(status().isOk());
        mvc.perform(get("/api/user/product/storefront"))
                .andExpect(jsonPath("$.data.groups[0].variants.length()").value(2))
                .andExpect(jsonPath("$.data.groups[0].variants[0].skuId").value("SP-AIR13-2"));
        PriceVO after = mapper.getById("SP-AIR13-1");
        assertEquals(0, after.getSkuStatus());
        assertEquals(skuVersion + 1, after.getSkuVersion());
        assertEquals(before.getQuoteVersion(), after.getQuoteVersion());
        assertEquals(before.getAvailable(), after.getAvailable());
        assertEquals(2, jdbc.queryForObject("SELECT COUNT(*) FROM listing_history WHERE target_type='SPU' AND target_id='AIR13' AND listing_version>?", Integer.class, spuVersion));
        change("SKU/SP-AIR13-1", 1, skuVersion).andExpect(status().isConflict());
    }

    @Test
    void lastConfigurationControlsVisibilityButStockDoesNot() throws Exception {
        mvc.perform(get("/api/user/product/storefront"))
                .andExpect(jsonPath("$.data.groups[*].variants[?(@.available == 0)]").isNotEmpty());
        PriceVO row = mapper.getById("SP-HP1-1");
        change("SKU/SP-HP1-1", 0, row.getSkuVersion()).andExpect(status().isOk());
        mvc.perform(get("/api/products/storefront"))
                .andExpect(jsonPath("$.groups[?(@.model.id == 'HP1')]").isEmpty());
        assertEquals(1, mapper.getById("SP-HP1-1").getSpuStatus());
        change("SKU/SP-HP1-1", 1, row.getSkuVersion()+1).andExpect(status().isOk());
        mvc.perform(get("/api/products/storefront"))
                .andExpect(jsonPath("$.groups[?(@.model.id == 'HP1')]").isNotEmpty());
    }

    @Test
    void rejectsUnauthorizedOrInvalidEdits() throws Exception {
        mvc.perform(get("/api/admin/listing/catalog")).andExpect(status().isUnauthorized());
        mvc.perform(put("/api/admin/listing/SPU/AIR13")).andExpect(status().isUnauthorized());
        change("SPU/AIR13", 2, 1).andExpect(status().isBadRequest());
    }
}
