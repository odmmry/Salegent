package com.salegent.vo;

import com.salegent.entity.Category;
import java.util.List;

/** groups 按型号组织，rankedSkus 单独保留跨型号的配置名次。 */
public record ProductRankingVO(List<Category> categories, List<ProductVO> groups, List<String> rankedSkus,
                               int matched, int comparable) {}
