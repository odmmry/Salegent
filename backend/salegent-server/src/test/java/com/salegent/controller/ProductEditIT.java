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
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.http.HttpMethod;
import java.awt.image.BufferedImage;
import java.util.List;
import java.io.ByteArrayOutputStream;
import javax.imageio.ImageIO;

/** 真实 MySQL 上的目录读写，测试完成后回滚全部商品变更。 */
@SpringBootTest
@AutoConfigureMockMvc
@Transactional
class ProductEditIT {
    @Autowired private MockMvc mvc;
    @Autowired private JdbcTemplate jdbc;
    @Autowired private com.salegent.service.EmployeeService employees;
    @Autowired private com.salegent.mapper.EmployeeMapper staff;
    private String token;

    @org.junit.jupiter.api.BeforeEach
    void login() {
        token = com.salegent.service.StaffFixture.token(employees, staff);
    }

    private static final String SPEC = """
        {"os":"Linux","cpu":"A","gpu":"B","ram_gb":"16","ssd_label":"512GB","weight_g":"1200"}
        """;
    private static final String FORM = """
        {"spuId":"TEST-EDIT","category":"laptop","name":"测试电脑","brand":"测试","contentVersion":1,
         "images":["upload:0"],"variants":[{"skuId":"TEST-EDIT-1","attributes":%s,"stock":"4","price":"12.35","shipping":"0"}]}
        """.formatted(SPEC);

    private MockMultipartFile part(String body) {
        return new MockMultipartFile("product", "form.json", "application/json", body.getBytes());
    }

    private ResultActions create(String body) throws Exception {
        var out = new ByteArrayOutputStream();
        ImageIO.write(new BufferedImage(2, 2, BufferedImage.TYPE_INT_RGB), "png", out);
        return mvc.perform(multipart("/api/admin/product").file(part(body))
                .file(new MockMultipartFile("files","photo.png","image/png",out.toByteArray()))
                .header("Authorization","Bearer " + token));
    }

    private ResultActions update(String body) throws Exception {
        return mvc.perform(multipart(HttpMethod.PUT,"/api/admin/product").file(part(body))
                .header("Authorization","Bearer " + token));
    }

    @Test
    void createThenEdit() throws Exception {
        create(FORM).andExpect(status().isOk());
        mvc.perform(get("/api/user/product/storefront"))
                .andExpect(jsonPath("$.data.groups[?(@.model.id == 'TEST-EDIT')]").isEmpty());
        String path = jdbc.queryForObject("SELECT images->>'$[0]' FROM product WHERE spu_id='TEST-EDIT'", String.class);
        mvc.perform(get(path)).andExpect(status().isOk()).andExpect(content().contentType("image/png"));
        String edit = FORM.replace("upload:0", path).replace("测试电脑","新版电脑")
                .replace("\"stock\":\"4\",\"price\":\"12.35\",\"shipping\":\"0\"", "\"price\":null");
        String extra = FORM.substring(FORM.indexOf("{\"skuId"), FORM.lastIndexOf("]"))
                .replace("TEST-EDIT-1","TEST-EDIT-2").replace("512GB","1TB");
        update(edit.replace("}]}", "}," + extra + "]}")).andExpect(status().isOk());
        assertEquals(0, jdbc.queryForObject("SELECT status FROM product_sku WHERE sku_id='TEST-EDIT-2'", Integer.class));
        update(edit).andExpect(status().isConflict());
        assertEquals(1235, jdbc.queryForObject("SELECT price_fen FROM sku_price WHERE sku_id='TEST-EDIT-1'", Integer.class));
        mvc.perform(get("/api/admin/listing/catalog").header("Authorization","Bearer " + token))
                .andExpect(jsonPath("$.data.groups[?(@.model.name == '新版电脑')]").isNotEmpty());
    }

    /** 在外层事务之外观察结果，确保失败时由业务事务自身回滚。 */
    @Test
    @Transactional(propagation = org.springframework.transaction.annotation.Propagation.NOT_SUPPORTED)
    void rollbackAfterPriceError() throws Exception {
        Integer before = jdbc.queryForObject("SELECT COUNT(*) FROM product_image", Integer.class);
        create(FORM.replace("12.35", "12.355")).andExpect(status().isBadRequest());
        assertEquals(before, jdbc.queryForObject("SELECT COUNT(*) FROM product_image", Integer.class));
        assertEquals(0, jdbc.queryForObject("SELECT COUNT(*) FROM product WHERE spu_id='TEST-EDIT'", Integer.class));
        assertEquals(0, jdbc.queryForObject("SELECT COUNT(*) FROM product_sku WHERE spu_id='TEST-EDIT'", Integer.class));
    }

    @Test
    void rejectInvalidData() throws Exception {
        mvc.perform(multipart("/api/admin/product").file(part(FORM))).andExpect(status().isUnauthorized());
        create(FORM.replace("upload:0","https://example.org/fake.png")).andExpect(status().isBadRequest());
        create(FORM.replace("TEST-EDIT-1","SP-AIR13-1")).andExpect(status().isConflict());
    }

    @Test
    void brandFilterAppliesToBothSearchPaths() throws Exception {
        mvc.perform(get("/api/user/product/schema"))
                .andExpect(jsonPath("$.data[?(@.id == 'laptop')].brands[*]").value(org.hamcrest.Matchers.hasItem("Apple")));
        mvc.perform(get("/api/user/product/candidates").param("category","laptop").param("brand","Apple"))
                .andExpect(jsonPath("$.data.groups").isNotEmpty())
                .andExpect(jsonPath("$.data.groups[*].model.brand").value(org.hamcrest.Matchers.everyItem(org.hamcrest.Matchers.is("Apple"))));
        String body = """
                {"category":"laptop","brand":"Apple","filters":[{"field":"ram_gb","operator":"gte","value":16}]}
                """;
        mvc.perform(post("/api/user/product/search").contentType("application/json").content(body))
                .andExpect(jsonPath("$.data.groups").isNotEmpty())
                .andExpect(jsonPath("$.data.groups[*].model.brand").value(org.hamcrest.Matchers.everyItem(org.hamcrest.Matchers.is("Apple"))));
        mvc.perform(post("/api/user/product/search").contentType("application/json").content(body.replace("Apple","%")))
                .andExpect(jsonPath("$.data.groups").isEmpty());
        mvc.perform(get("/api/user/product/candidates").param("brand","  ")).andExpect(status().isBadRequest());
    }

    private ResultActions search(String filters) throws Exception {
        return mvc.perform(post("/api/user/product/search").contentType("application/json")
                .content("{\"category\":\"it_watch\",\"filters\":[" + filters + "]}"));
    }

    @Test
    void sharedFieldsTypedSearchAndClearingOptionalValues() throws Exception {
        String type = """
            {"id":"it_watch","label":"手表测试","fields":[
              {"key":"weight_g","required":true,"filterable":true},
              {"key":"it_heart","label":"心率","dataType":"BOOLEAN","filterable":true},
              {"key":"it_depth","label":"防水","dataType":"ENUM","options":["3ATM","5ATM"],"filterable":true},
              {"key":"it_note","label":"说明","dataType":"STRING","filterable":false}]}
            """;
        mvc.perform(post("/api/admin/product/types").contentType("application/json").content(type))
                .andExpect(status().isUnauthorized());
        mvc.perform(post("/api/admin/product/types").contentType("application/json").content(type)
                .header("Authorization","Bearer "+token)).andExpect(status().isOk());
        mvc.perform(get("/api/user/product/schema"))
                .andExpect(jsonPath("$.data[?(@.id == 'it_watch')].fields[*].key")
                        .value(org.hamcrest.Matchers.contains("weight_g","it_heart","it_depth")));
        String watch = FORM.replace("laptop","it_watch").replace("测试电脑","测试手表")
                .replace(SPEC, """
                        {"weight_g":"36","it_heart":"true","it_depth":"5ATM"}
                        """);
        create(watch).andExpect(status().isOk());
        String heart = "{\"field\":\"it_heart\",\"operator\":\"eq\",\"value\":true}";
        search(heart).andExpect(jsonPath("$.data.groups").isEmpty());
        jdbc.update("UPDATE product SET status=1 WHERE spu_id='TEST-EDIT'");
        search(heart + """
            ,{"field":"weight_g","operator":"lte","value":40},
             {"field":"it_depth","operator":"in","value":["3ATM","5ATM"]}
            """).andExpect(jsonPath("$.data.groups[0].variants[0].skuId").value("TEST-EDIT-1"));
        search(heart.replace("true","false")).andExpect(jsonPath("$.data.groups").isEmpty());
        search(heart.replace("it_heart","ram_gb")).andExpect(status().isBadRequest());
        search(heart.replace("it_heart","it_note").replace("true","\"note\"")).andExpect(status().isBadRequest());
        search(heart.replace("true","\"true\"")).andExpect(status().isBadRequest());
        search(heart.replace("eq","lte")).andExpect(status().isBadRequest());
        search(heart.replace("it_heart","it_depth").replace("true","\"10ATM\"")).andExpect(status().isBadRequest());

        String image = jdbc.queryForObject("SELECT images->>'$[0]' FROM product WHERE spu_id='TEST-EDIT'",String.class);
        update(watch.replace("upload:0",image).replace("\"it_heart\":\"true\",","")
                .replace("\"stock\":\"4\",\"price\":\"12.35\",\"shipping\":\"0\"","\"price\":null"))
                .andExpect(status().isOk());
        search(heart).andExpect(jsonPath("$.data.groups").isEmpty());
        search(heart.replace("true","false")).andExpect(jsonPath("$.data.groups").isEmpty());
    }

    @Test
    void computerTypeBoundariesAndNumericComparison() throws Exception {
        String path = "/api/user/product/search";
        String query = """
            {"category":"laptop","filters":[{"field":"ram_gb","operator":"gte","value":24},
                {"field":"cpu","operator":"contains","value":"M4"}]}
            """;
        mvc.perform(post(path).contentType("application/json").content(query))
                .andExpect(jsonPath("$.data.groups[0].variants[0].skuId").value("SP-AIR13-3"));
        mvc.perform(post(path).contentType("application/json").content(query.replace("ram_gb","power_w")))
                .andExpect(status().isBadRequest());
        mvc.perform(post(path).contentType("application/json").content(query.replace("ram_gb","screen_size")))
                .andExpect(status().isOk()).andExpect(jsonPath("$.data.groups").isEmpty());
    }

    @Test
    void capacityAndPrefixUseTheSameSku() throws Exception {
        create(FORM.replace("512GB","1.5 TB").replace("Linux","Linux 6")).andExpect(status().isOk());
        jdbc.update("UPDATE product SET status=1 WHERE spu_id='TEST-EDIT'");
        String path = "/api/user/product/search";
        String query = """
            {"category":"laptop","ids":["TEST-EDIT-1"],"filters":[
                {"field":"ssd_label","operator":"gte","value":1500},
                {"field":"os","operator":"starts_with","value":"linux"}]}
            """;
        mvc.perform(post(path).contentType("application/json").content(query))
                .andExpect(jsonPath("$.data.groups[0].variants[0].skuId").value("TEST-EDIT-1"));
        for (String miss : List.of(query.replace("1500","1501"),query.replace("starts_with","not_starts_with"))) {
            mvc.perform(post(path).contentType("application/json").content(miss))
                    .andExpect(status().isOk()).andExpect(jsonPath("$.data.groups").isEmpty());
        }
        mvc.perform(post(path).contentType("application/json").content(query.replace("ssd_label","os")))
                .andExpect(status().isBadRequest());
    }
}
