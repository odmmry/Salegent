package com.salegent.service.impl;

import com.salegent.dto.ProductRankingDTO;
import com.salegent.dto.ProductRankingDTO.Order;
import com.salegent.entity.SpecField;
import com.salegent.entity.SpecTemplate;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashSet;
import java.util.List;
import java.util.Random;
import org.junit.jupiter.api.Test;
import org.springframework.web.server.ResponseStatusException;
import static org.junit.jupiter.api.Assertions.*;

class CatalogRankingTest {
    private final SpecTemplate schema = new SpecTemplate(List.of(
            SpecField.builder().key("mass").filterable(true).dataType("NUMBER").build(),
            SpecField.builder().key("ram").filterable(true).dataType("INTEGER").build(),
            SpecField.builder().key("disk").filterable(true).dataType("CAPACITY").build(),
            SpecField.builder().key("internal").filterable(false).dataType("NUMBER").build(),
            SpecField.builder().key("color").filterable(true).dataType("STRING").build()));

    private CatalogRanking rank(String mode, int limit, Order... orders) {
        return new CatalogRanking(schema, new ProductRankingDTO("cam", List.of(), null, null, List.of(orders), mode, limit));
    }

    @Test void laterVariantChangesWinnerAndMissingFieldsAreCounted() {
        var r = rank("brand", 2, new Order("mass","min"), new Order("price","min"));
        assertEquals(List.of("$.mass"), r.paths());
        r.accept("s1", "x", "ＡＢ C", 2, new String[]{"1.55"});
        r.accept("s2", "y", "D", 3, new String[]{"1.52"});
        r.accept("s3", "z", "E", 6, new String[]{"1.50"});
        r.accept("s4", "x", " ab   c ", 4, new String[]{"1.35"});
        r.accept("s5", "x", "ＡＢ C", 1, new String[]{"1.35"});
        r.accept("s6", "z", "", 1, new String[]{"1"});
        r.accept("s7", "z", "F", 1, new String[]{null});
        assertEquals(List.of("s5","s3"), r.skus());
        assertEquals(7, r.matched());
        assertEquals(5, r.comparable());
    }

    @Test void normalizeCapacityAndTieBreakBySku() {
        var r = rank("none", 3, new Order("disk","max"));
        r.accept("z","m","B",1,new String[]{"1 TB"});
        r.accept("b","m","B",9,new String[]{"1000GB"});
        r.accept("a","m","B",2,new String[]{"1.5TB"});
        r.accept("c","m","B",8,new String[]{"2TB + 1TB"});
        assertEquals(List.of("a","b","z"), r.skus());
        var price = rank("spu",3,new Order("price","min"));
        price.accept("x","m","B",99,new String[0]);
        price.accept("y","m","B",88,new String[0]);
        assertEquals(List.of("y"),price.skus());
    }

    @Test void compareStreamingRanksWithFullSortUnderRepeatedEvictionAndTies() {
        record Item(String sku, String model, String brand, int ram, int amount) {}
        var random = new Random(37343);
        for (String mode : List.of("spu","brand","none")) {
            for (int k = 1; k <= 3; k++) {
                for (int round = 0; round < 40; round++) {
                    var ranking = rank(mode, k, new Order("ram","max"), new Order("price","min"));
                    var all = new ArrayList<Item>();
                    int size = random.nextInt(200);
                    for (int n = 0; n < size; n++) {
                        int model = random.nextInt(20);
                        var x = new Item("S"+n, "M"+model, "B"+(model%5),
                                         random.nextInt(5)*8, random.nextInt(6));
                        ranking.accept(x.sku(), x.model(), x.brand(), x.amount(),
                                new String[]{x.ram() > 0 ? String.valueOf(x.ram()) : null});
                        if (x.ram() > 0) all.add(x);
                    }
                    all.sort(Comparator.comparingInt(Item::ram).reversed()
                            .thenComparingInt(Item::amount).thenComparing(Item::sku));
                    var seen = new HashSet<String>();
                    var expected = all.stream().filter(x -> seen.add(switch(mode) {
                        case "brand" -> x.brand();
                        case "spu" -> x.model();
                        default -> x.sku();
                    })).limit(k).map(Item::sku).toList();
                    assertEquals(size, ranking.matched());
                    assertEquals(all.size(), ranking.comparable());
                    assertEquals(expected, ranking.skus());
                }
            }
        }
    }

    @Test void rejectUntrustedInputsAndInvalidIntegers() {
        for (var key : List.of("color", "internal", "nonexistent", "$.mass")) {
            assertThrows(ResponseStatusException.class, () -> rank("spu", 3, new Order(key,"min")));
        }
        var key = new Order("ram","min");
        assertThrows(ResponseStatusException.class, () -> rank("other",2,key));
        assertThrows(ResponseStatusException.class, () -> rank("brand",4,key));
        assertThrows(ResponseStatusException.class, () -> rank("brand",1,key,key));
        assertThrows(ResponseStatusException.class, () -> rank("none",2,new Order("price","unknown")));
        var r = rank("spu", 1, key);
        for (String text : List.of("0","-1","3.1","n/a"," 16 ")) r.accept("x","m",null,3,new String[]{text});
        assertEquals(0,r.comparable());
        assertEquals(5,r.matched());
    }
}
