package com.salegent.service.impl;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.salegent.entity.Category;
import com.salegent.mapper.CatalogMapper;
import org.junit.jupiter.api.*;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.transaction.support.TransactionSynchronizationManager;

import java.util.List;
import java.util.Map;
import java.util.concurrent.*;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

/** 只复用版本匹配的属性定义。候选、品牌、实时价格和库存始终回到查询层。 */
class CandidateMetadataTest {
    private final CatalogMapper mapper = mock(CatalogMapper.class);
    private final CandidateService service = new CandidateService(mapper, new ObjectMapper());

    @BeforeEach void setup() {
        ReflectionTestUtils.setField(service, "cacheMetadata", true);
        TransactionSynchronizationManager.setCurrentTransactionReadOnly(true);
        when(mapper.generation()).thenReturn("a");
        when(mapper.listCategories()).thenReturn(List.of(new Category("demo","测试","demo")));
        when(mapper.listTemplates()).thenReturn(List.of(Map.of("template_id","demo","fields",
                "[{\"key\":\"ram\",\"label\":\"内存\",\"filterable\":true,\"dataType\":\"INTEGER\"}]")));
    }

    @AfterEach void cleanup() {
        TransactionSynchronizationManager.clear();
    }

    private Map<String,Object> offer(int price, int stock) {
        var row = new java.util.HashMap<String,Object>(Map.of("sku_id","sample", "spu_id","model", "name","演示", "category_id","demo",
                "brand","A", "attributes","{\"ram\":16}", "price_fen",price,
                "shipping_fen",0,"on_hand",stock,"reserved",1));
        row.put("content_version", 1);
        return row;
    }

    @Test void reuseMetadataButReadOffersAndBrandsAgain() {
        when(mapper.listListedBrands()).thenReturn(List.of(Map.of("category_id","demo","brand","A")))
                .thenReturn(List.of(Map.of("category_id","demo","brand","B")));
        when(mapper.candidates(null,"demo",null,null,List.of(),null))
                .thenReturn(new java.util.ArrayList<>(List.of(offer(9900,5))))
                .thenReturn(new java.util.ArrayList<>(List.of(offer(8800,2))))
                .thenReturn(new java.util.ArrayList<>());
        assertEquals(List.of("A"),service.schemas().get(0).brands());
        var first = service.page(null,"demo",null,null,List.of(),null);
        assertEquals(9900,first.groups().get(0).getVariants().get(0).getTotalFen());
        first.categories().get(0).setLabel("修改响应副本");
        var next = service.page(null,"demo",null,null,List.of(),null);
        assertEquals("测试",next.categories().get(0).getLabel());
        var item = next.groups().get(0).getVariants().get(0);
        assertEquals(8800,item.getTotalFen());
        assertEquals(1,item.getAvailable());
        assertTrue(service.page(null,"demo",null,null,List.of(),null).groups().isEmpty());
        assertEquals(List.of("B"),service.schemas().get(0).brands());
        verify(mapper,times(5)).generation();
        verify(mapper).listTemplates();
    }

    @Test void refreshAfterVersionChangeAndBypassWriteTransactions() {
        assertEquals("测试",service.schemas().get(0).label());
        TransactionSynchronizationManager.setCurrentTransactionReadOnly(false);
        when(mapper.listCategories()).thenReturn(List.of(new Category("demo","未提交","demo")));
        assertEquals("未提交",service.schemas().get(0).label());
        TransactionSynchronizationManager.setCurrentTransactionReadOnly(true);
        assertEquals("测试",service.schemas().get(0).label());
        when(mapper.generation()).thenReturn("b");
        when(mapper.listCategories()).thenReturn(List.of(new Category("demo","已更新","demo")));
        assertEquals("已更新",service.schemas().get(0).label());
        verify(mapper,times(3)).listTemplates();
    }

    @Test void missingGenerationOrDisabledCacheFallsBackToLiveMetadata() {
        when(mapper.generation()).thenReturn(null);
        service.schemas();
        service.schemas();
        ReflectionTestUtils.setField(service, "cacheMetadata", false);
        service.schemas();
        service.schemas();
        verify(mapper,times(2)).generation();
        verify(mapper,times(4)).listTemplates();
    }

    @Test void concurrentColdStartLoadsOneSnapshot() throws Exception {
        int count = 16;
        var barrier = new CyclicBarrier(count);
        try (var executor = Executors.newFixedThreadPool(count)) {
            var futures = new java.util.ArrayList<Future<String>>();
            for (int i=0; i<count; i++) {
                futures.add(executor.submit(() -> {
                    TransactionSynchronizationManager.setCurrentTransactionReadOnly(true);
                    try {
                        barrier.await(5,TimeUnit.SECONDS);
                        return service.schemas().get(0).label();
                    } finally {
                        TransactionSynchronizationManager.clear();
                    }
                }));
            }
            for (var f : futures) assertEquals("测试",f.get(10,TimeUnit.SECONDS));
        }
        verify(mapper,times(count)).generation();
        verify(mapper).listCategories();
        verify(mapper).listTemplates();
    }
}
