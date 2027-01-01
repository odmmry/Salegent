package com.salegent.controller;

import com.salegent.service.CustomerTokenService;
import jakarta.servlet.http.Cookie;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.transaction.annotation.Transactional;

import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

/** 使用真实顾客令牌检查隔离、合计与目录变更。 */
@SpringBootTest
@AutoConfigureMockMvc
@Transactional
class CartIT {
    @Autowired MockMvc mvc;
    @Autowired JdbcTemplate jdbc;
    @Autowired org.apache.ibatis.session.SqlSession sqlSession;
    private static final String CART = "/api/user/cart";
    private static final String ITEM = CART + "/SP-AIR13-1";

    private Cookie register(String name) throws Exception {
        return mvc.perform(post("/api/user/account/register").contentType("application/json")
                .content("{\"username\":\"" + name + "\",\"password\":\"cart-test-123\"}"))
                .andExpect(status().isOk()).andReturn().getResponse().getCookie(CustomerTokenService.COOKIE);
    }

    @Test
    void isolatedCarts() throws Exception {
        mvc.perform(get(CART)).andExpect(status().isUnauthorized());
        Cookie a = register("cart_test_a"), b = register("cart_test_b");
        for (int i = 1; i <= 2; i++) {
            mvc.perform(post(ITEM).cookie(a).contentType("application/json").content("{}"))
                    .andExpect(status().isOk()).andExpect(jsonPath("$.data.count").value(i))
                    .andExpect(jsonPath("$.data.items.length()").value(1));
        }
        String id = jdbc.queryForObject("SELECT id FROM customer WHERE username='cart_test_a'", String.class);
        mvc.perform(get(CART).cookie(b).param("id", id).param("customerId", id))
                .andExpect(jsonPath("$.data.count").value(0));
        mvc.perform(delete(ITEM).cookie(b).param("customerId", id)).andExpect(status().isOk());
        mvc.perform(patch(ITEM).cookie(a).contentType("application/json").content("{}"))
                .andExpect(jsonPath("$.data.count").value(1));
        jdbc.update("UPDATE sku_price SET price_fen=12345 WHERE sku_id='SP-AIR13-1'");
        sqlSession.clearCache(); // 测试使用 JDBC 模拟另一请求改价或下架，清除本测试事务内的查询缓存。
        mvc.perform(get(CART).cookie(a)).andExpect(jsonPath("$.data.totalFen").value(12345));
        jdbc.update("UPDATE product SET status=0 WHERE spu_id='AIR13'");
        sqlSession.clearCache(); // 测试使用 JDBC 模拟另一请求改价或下架，清除本测试事务内的查询缓存。
        mvc.perform(get(CART).cookie(a)).andExpect(jsonPath("$.data.totalFen").value(0))
                .andExpect(jsonPath("$.data.items[0].issue").value("已下架"));
        mvc.perform(delete(ITEM).cookie(a)).andExpect(jsonPath("$.data.count").value(0));
    }

    @Test
    void checksAssistantPrice() throws Exception {
        Cookie buyer = register("cart_test_preview");
        jdbc.update("UPDATE sku_price SET price_fen=749900 WHERE sku_id='SP-AIR13-1'");
        mvc.perform(post(ITEM).cookie(buyer).param("expectedUnitFen", "749900")
                .contentType("application/json").content("{}"))
                .andExpect(status().isOk()).andExpect(jsonPath("$.data.count").value(1));
        mvc.perform(post(ITEM).cookie(buyer).param("expectedUnitFen", "599900")
                .contentType("application/json").content("{}")).andExpect(status().isConflict());
    }

    @Test
    void changedSpecsAtTheSamePriceRequireAnotherConfirmation() throws Exception {
        Cookie buyer = register("cart_test_revision");
        int before = jdbc.queryForObject("SELECT content_version FROM product WHERE spu_id='AIR13'", Integer.class);
        long price = jdbc.queryForObject("SELECT price_fen+shipping_fen FROM sku_price WHERE sku_id='SP-AIR13-1'", Long.class);
        jdbc.update("UPDATE product SET content_version=content_version+1 WHERE spu_id='AIR13'");
        jdbc.update("UPDATE product_sku SET attributes=JSON_SET(attributes, '$.ram_gb', 8) WHERE sku_id='SP-AIR13-1'");
        mvc.perform(post(ITEM).cookie(buyer).param("expectedUnitFen", Long.toString(price))
                .param("expectedContentVersion", Integer.toString(before))
                .contentType("application/json").content("{}")).andExpect(status().isConflict());
        mvc.perform(get(CART).cookie(buyer)).andExpect(jsonPath("$.data.count").value(0));
        mvc.perform(post(ITEM).cookie(buyer).param("expectedUnitFen", Long.toString(price))
                .param("expectedContentVersion", Integer.toString(before+1))
                .contentType("application/json").content("{}")).andExpect(status().isOk())
                .andExpect(jsonPath("$.data.count").value(1));
    }

    @Test
    void rejectsSoldOut() throws Exception {
        mvc.perform(post(CART + "/SP-AIR15-3").cookie(register("cart_test_c"))
                .contentType("application/json").content("{}")).andExpect(status().isConflict());
    }
}
