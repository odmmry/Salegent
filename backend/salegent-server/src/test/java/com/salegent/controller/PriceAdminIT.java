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

import java.math.BigDecimal;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

/** 使用本地开发库，测试结束由 Spring 回滚所有改价和历史记录。 */
@SpringBootTest
@AutoConfigureMockMvc
@Transactional
class PriceAdminIT {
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

    private ResultActions save(String price, int version) throws Exception {
        return mvc.perform(put("/api/admin/price/SP-AIR13-1")
                .header("Authorization", "Bearer " + token)
                .contentType("application/json")
                .content("{\"price\":\"" + price + "\",\"quoteVersion\":" + version + "}"));
    }

    @Test
    void rejectsUnauthorizedAndInvalidChanges() throws Exception {
        mvc.perform(get("/api/admin/price/list")).andExpect(status().isUnauthorized());
        mvc.perform(put("/api/admin/price/SP-AIR13-1").header("Authorization", "Bearer wrong"))
                .andExpect(status().isUnauthorized());
        for (String amount : new String[]{"0", "-1", "1.234", "21474836.48"}) {
            save(amount, 1).andExpect(status().isBadRequest());
        }
    }

    @Test
    void changesPriceOnceAndRejectsStaleVersion() throws Exception {
        PriceVO before = mapper.getById("SP-AIR13-1");
        int version = before.getQuoteVersion();
        int cents = before.getPriceFen() == 618888 ? 618899 : 618888;
        String price = BigDecimal.valueOf(cents, 2).toPlainString();
        save(price, version).andExpect(status().isOk())
                .andExpect(jsonPath("$.data.priceFen").value(cents))
                .andExpect(jsonPath("$.data.quoteVersion").value(version + 1));
        mvc.perform(get("/api/user/product/storefront")).andExpect(status().isOk())
                .andExpect(jsonPath("$.data.groups[0].variants[0].totalFen").value(cents + before.getShippingFen()));
        save("6378.50", version).andExpect(status().isConflict());
        assertEquals(0, mapper.updatePrice("SP-AIR13-1", 111, version));
        assertEquals(cents, mapper.getById("SP-AIR13-1").getPriceFen());
        assertEquals(1, jdbc.queryForObject("SELECT COUNT(*) FROM price_history WHERE sku_id=? AND quote_version=? AND old_price_fen=? AND new_price_fen=?",
                Integer.class, before.getSkuId(), version + 1, before.getPriceFen(), cents));
    }
}
