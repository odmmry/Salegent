package com.salegent.controller;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.salegent.entity.CartRow;
import com.salegent.mapper.CartMapper;
import com.salegent.service.CartService;
import com.salegent.service.CustomerTokenService;
import com.salegent.service.impl.CartServiceImpl;
import jakarta.servlet.http.Cookie;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.BeanPropertyRowMapper;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
import java.util.UUID;
import java.util.concurrent.CyclicBarrier;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

/** 使用真实顾客令牌检查隔离、合计与目录变更。 */
@SpringBootTest
@AutoConfigureMockMvc
@Transactional
class CartIT {
    @Autowired MockMvc mvc;
    @Autowired JdbcTemplate jdbc;
    @Autowired org.apache.ibatis.session.SqlSession sqlSession;
    @Autowired CartMapper mapper;
    @Autowired CartService carts;
    @Autowired ObjectMapper json;
    private static final String CART = "/api/user/cart";
    private static final String ITEM = CART + "/SP-AIR13-1";

    private Cookie register(String name) throws Exception {
        return mvc.perform(post("/api/user/account/register").contentType("application/json")
                .content("{\"username\":\"" + name + "\",\"password\":\"cart-test-123\"}"))
                .andExpect(status().isOk()).andReturn().getResponse().getCookie(CustomerTokenService.COOKIE);
    }

    @Test
    void addKeyIsScopedToCustomerAndBoundToAllParameters() throws Exception {
        Cookie a = register("receipt_alpha"), b = register("receipt_beta");
        String key = UUID.randomUUID().toString();
        String type = "application/json";
        mvc.perform(post(ITEM).cookie(a).contentType(type).header("Idempotency-Key", "1-1-1-1-1"))
                .andExpect(status().isBadRequest());
        mvc.perform(post(ITEM).cookie(a).contentType(type).header("Idempotency-Key", key))
                .andExpect(status().isOk()).andExpect(jsonPath("$.data.count").value(1));
        mvc.perform(post(ITEM).cookie(b).contentType(type).header("Idempotency-Key", key))
                .andExpect(status().isOk()).andExpect(jsonPath("$.data.count").value(1));
        mvc.perform(post(CART + "/SP-AIR13-2").cookie(a).contentType(type).header("Idempotency-Key", key))
                .andExpect(status().isConflict());
        mvc.perform(post(ITEM).cookie(a).contentType(type).header("Idempotency-Key", key).param("expectedUnitFen", "599900"))
                .andExpect(status().isConflict());
        mvc.perform(post(ITEM).cookie(a).contentType(type).header("Idempotency-Key", key).param("expectedContentVersion", "1"))
                .andExpect(status().isConflict());
        mvc.perform(delete(ITEM).cookie(a)).andExpect(status().isOk());
        mvc.perform(post(ITEM).cookie(a).contentType(type).header("Idempotency-Key", key.toUpperCase()))
                .andExpect(status().isOk()).andExpect(jsonPath("$.data.count").value(0));
        mvc.perform(get(CART).cookie(b)).andExpect(jsonPath("$.data.count").value(1));
    }

    @Test
    void cleanupPreservesFreshReceipts() throws Exception {
        Cookie cookie = register("receipt_gc");
        String old = UUID.randomUUID().toString(), fresh = UUID.randomUUID().toString();
        for (String key : new String[]{old, fresh}) {
            mvc.perform(post(ITEM).cookie(cookie).contentType("application/json").header("Idempotency-Key", key))
                    .andExpect(status().isOk());
        }
        jdbc.update("UPDATE cart_add_receipt SET created_at=0 WHERE request_id=UUID_TO_BIN(?)", old);
        mapper.purgeAddReceipts();
        String count = "SELECT COUNT(*) FROM cart_add_receipt WHERE request_id=UUID_TO_BIN(?)";
        assertEquals(0, jdbc.queryForObject(count, Integer.class, old));
        assertEquals(1, jdbc.queryForObject(count, Integer.class, fresh));
    }

    @Test
    @Transactional(propagation = Propagation.NOT_SUPPORTED)
    void failedAddRollsBackReceiptAndConcurrentRetriesOnlyAddOnce() throws Exception {
        // 每个请求必须单独提交或回滚。外层测试事务会掩盖失败回滚，也会阻塞并发线程。
        String name = "race_" + UUID.randomUUID().toString().replace("-", "").substring(0, 16);
        Cookie cookie = register(name);
        long owner = jdbc.queryForObject("SELECT id FROM customer WHERE username=?", Long.class, name);
        String key = UUID.randomUUID().toString();
        String receipts = "SELECT COUNT(*) FROM cart_add_receipt WHERE customer_id=?";
        String items = "SELECT COALESCE(SUM(quantity),0) FROM cart_item WHERE customer_id=?";
        try {
            mvc.perform(post(ITEM).cookie(cookie).contentType("application/json").header("Idempotency-Key", key)
                    .param("expectedUnitFen", "-1")).andExpect(status().isConflict());
            assertEquals(0, jdbc.queryForObject(receipts, Integer.class, owner));
            assertEquals(0, jdbc.queryForObject(items, Integer.class, owner));
            var gate = new CyclicBarrier(12);
            try (var pool = Executors.newFixedThreadPool(12)) {
                var jobs = java.util.stream.IntStream.range(0, 12).mapToObj(i -> pool.submit(() -> {
                    gate.await(15, TimeUnit.SECONDS);
                    mvc.perform(post(ITEM).cookie(cookie).contentType("application/json").header("Idempotency-Key", key))
                            .andExpect(status().isOk()).andExpect(jsonPath("$.data.count").value(1));
                    return true;
                })).toList();
                for (var job : jobs) assertTrue(job.get(25, TimeUnit.SECONDS));
            }
            assertEquals(1, jdbc.queryForObject(receipts, Integer.class, owner));
            assertEquals(1, jdbc.queryForObject(items, Integer.class, owner));
            assertEquals(1, jdbc.queryForObject(receipts + " AND replayed=TRUE", Integer.class, owner));
        } finally {
            jdbc.update("DELETE FROM cart_item WHERE customer_id=?", owner);
            jdbc.update("DELETE FROM cart_add_receipt WHERE customer_id=?", owner);
            jdbc.update("DELETE FROM customer WHERE id=? AND username=?", owner, name);
        }
    }

    @Test
    void allCartItemsMatchCatalogViewBeforeAndAfterTemplateChange() throws Exception {
        register("cart_template_check");
        long owner = jdbc.queryForObject("SELECT id FROM customer WHERE username='cart_template_check'", Long.class);
        int count = jdbc.update("INSERT INTO cart_item(customer_id,sku_id,quantity) SELECT ?,sku_id,1 FROM product_sku", owner);
        assertTrue(count > 1);
        assertTrue(jdbc.queryForObject("SELECT COUNT(DISTINCT category_id) FROM product", Integer.class) >= 2);
        compareCart(owner, count);
        // 包括排序值相同的字段、布尔值、中文引号和新增选项，防止模板顺序或转义发生变化。
        jdbc.update("""
            INSERT INTO attribute_definition(code,label,data_type,unit,options_json)
            VALUES ('cart_wireless','是否支持"无线"','BOOLEAN','',JSON_ARRAY()),
                   ('cart_colour','颜色','ENUM','',JSON_ARRAY('灰','白'))
            """);
        jdbc.update("""
            INSERT INTO product_type_attribute(type_id,attribute_code,is_required,filterable,sort_order)
            VALUES ('laptop','cart_wireless',0,1,1),('laptop','cart_colour',0,1,1)
            """);
        jdbc.update("""
            UPDATE product_sku SET attributes=JSON_SET(attributes,'$.cart_wireless',true,'$.cart_colour','灰')
            WHERE sku_id='SP-AIR13-1'
            """);
        sqlSession.clearCache();
        compareCart(owner, count);
        assertTrue(carts.list(owner).items().stream().anyMatch(i ->
                i.skuId().equals("SP-AIR13-1") && i.specs().contains("无线") && i.specs().contains("灰")));
    }

    @Test
    void sharedTemplateDoesNotMergeSkusMultiplyTotalsOrExposeAnotherCart() throws Exception {
        register("cart_group");
        register("cart_neighbor");
        long owner = jdbc.queryForObject("SELECT id FROM customer WHERE username='cart_group'", Long.class);
        long neighbor = jdbc.queryForObject("SELECT id FROM customer WHERE username='cart_neighbor'", Long.class);
        jdbc.update("""
            INSERT INTO cart_item(customer_id,sku_id,quantity,added_at) VALUES
              (?,'SP-AIR13-2',2,'2025-01-01 10:00:00'),
              (?,'SP-AIR13-1',1,'2025-01-01 10:00:00'),
              (?,'SP-AIR13-1',4,'2025-01-01 11:00:00')
            """, owner, owner, neighbor);
        compareCart(owner, 2);
        var cart = carts.list(owner);
        assertEquals(3, cart.count());
        assertEquals("SP-AIR13-1", cart.items().getFirst().skuId());
        assertEquals(2, cart.items().getLast().quantity());
        assertEquals(4, carts.list(neighbor).count());
        // 缺失模板时沿用旧查询的内连接语义，保留原购物车记录以便模板修复后恢复。
        jdbc.update("DELETE FROM product_type_attribute WHERE type_id='laptop'");
        sqlSession.clearCache();
        compareCart(owner, 0);
        assertEquals(2, jdbc.queryForObject("SELECT COUNT(*) FROM cart_item WHERE customer_id=?", Integer.class, owner));
    }

    private com.fasterxml.jackson.databind.JsonNode displayFields(com.fasterxml.jackson.databind.JsonNode fields) {
        for (var field : fields) {
            ((com.fasterxml.jackson.databind.node.ObjectNode) field).retain("key", "label", "unit", "dataType");
        }
        return fields;
    }

    private void compareCart(long owner, int count) throws Exception {
        var original = jdbc.query("""
            SELECT i.sku_id, i.quantity, p.name, p.images->>'$[0]' AS image,
                   CAST(s.attributes AS CHAR) AS attributes, CAST(t.fields AS CHAR) AS fields,
                   (p.status=1 AND s.status=1) AS listed, v.on_hand-v.reserved AS available,
                   q.price_fen+q.shipping_fen AS unit_fen
            FROM cart_item i JOIN product_sku s ON i.sku_id=s.sku_id
            JOIN product p ON s.spu_id=p.spu_id JOIN category c ON c.category_id=p.category_id
            JOIN product_type_fields t ON t.template_id=c.template_id
            JOIN sku_price q ON q.sku_id=i.sku_id JOIN inventory v ON v.sku_id=i.sku_id
            WHERE i.customer_id=? ORDER BY i.added_at DESC,i.sku_id
            """, new BeanPropertyRowMapper<>(CartRow.class), owner);
        var actual = mapper.list(owner);
        assertEquals(count, original.size());
        assertEquals(count, actual.size());
        for (int i=0; i<count; i++) {
            var expected = displayFields(json.readTree(original.get(i).getFields()));
            assertEquals(original.get(i).getSkuId(), actual.get(i).getSkuId());
            assertNotNull(actual.get(i).getTemplate());
            assertEquals(expected, displayFields(json.valueToTree(actual.get(i).getTemplate())), original.get(i).getSkuId());
        }
        CartMapper oldMapper = mock(CartMapper.class);
        when(oldMapper.list(owner)).thenReturn(original);
        assertEquals(json.writeValueAsString(new CartServiceImpl(oldMapper, json).list(owner)),
                     json.writeValueAsString(carts.list(owner)));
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
