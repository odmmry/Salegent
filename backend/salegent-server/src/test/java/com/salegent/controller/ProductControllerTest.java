package com.salegent.controller;

import com.salegent.client.AgentClient;
import com.salegent.exception.AgentUnavailableException;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.web.servlet.MockMvc;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

/** 使用商城样本进行 HTTP 层回归测试，隔离外部 Python 服务。 */
@SpringBootTest(properties = "catalog.dir=../../samples/catalog-v1")
@AutoConfigureMockMvc
class ProductControllerTest {

    @Autowired
    private MockMvc mvc;

    @MockitoBean
    private AgentClient agentClient;

    @Test
    void wrapsUserResponseAndKeepsLegacyList() throws Exception {
        mvc.perform(get("/api/user/product/storefront"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(1))
                .andExpect(jsonPath("$.data.groups[0].model.id").value("AIR13"));
        mvc.perform(get("/api/products/storefront"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.groups[0].model.id").value("AIR13"));
        verifyNoInteractions(agentClient);
    }

    @Test
    void rejectsUnknownSkuAndBadEditionLocally() throws Exception {
        mvc.perform(get("/api/user/compatibility/missing/vba"))
                .andExpect(status().isNotFound()).andExpect(jsonPath("$.code").value(0));
        mvc.perform(get("/api/user/compatibility/SP-G14-1/vba?lt=invalid"))
                .andExpect(status().isBadRequest()).andExpect(jsonPath("$.code").value(0));
        verifyNoInteractions(agentClient);
    }

    @Test
    void keepsCatalogAvailableDuringAgentFailure() throws Exception {
        when(agentClient.check(any())).thenThrow(new AgentUnavailableException("核对服务暂不可用", null));
        mvc.perform(get("/api/user/compatibility/SP-G14-1/vba"))
                .andExpect(status().isServiceUnavailable())
                .andExpect(jsonPath("$.code").value(0))
                .andExpect(jsonPath("$.msg").value("核对服务暂不可用"));
        mvc.perform(get("/api/user/product/computer/list"))
                .andExpect(status().isOk()).andExpect(jsonPath("$.code").value(1));
    }
}
