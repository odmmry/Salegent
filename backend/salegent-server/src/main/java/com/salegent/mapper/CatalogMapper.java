package com.salegent.mapper;

import com.salegent.entity.Category;
import com.salegent.dto.AttributePredicate;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.cursor.Cursor;

import java.util.List;
import java.util.Map;

/** MyBatis 批量查询。每个方法对应 CatalogMapper.xml 中的一条 SQL。 */
@Mapper
public interface CatalogMapper {

    @org.apache.ibatis.annotations.Select("SELECT generation FROM catalog_generation WHERE id=1")
    String generation();

    List<Map<String, Object>> candidates(
            @org.apache.ibatis.annotations.Param("after") String after,
            @org.apache.ibatis.annotations.Param("category") String category,
            @org.apache.ibatis.annotations.Param("budget") Long budget,
            @org.apache.ibatis.annotations.Param("ids") List<String> ids,
            @org.apache.ibatis.annotations.Param("filters") List<AttributePredicate> filters,
            @org.apache.ibatis.annotations.Param("brand") String brand);

    Cursor<Map<String, Object>> rankingRows(
            @Param("category") String category, @Param("budget") Long budget,
            @Param("filters") List<AttributePredicate> filters, @Param("brand") String brand,
            @Param("paths") List<String> paths);

    List<Map<String, String>> listListedBrands();

    List<String> listHiddenSkuIds();

    List<Category> listCategories();

    List<Map<String, String>> listTemplates();

    List<Map<String, String>> listModels();

    List<Map<String, String>> listProducts();

    List<Map<String, Object>> listOffers();
}
