package com.salegent.mapper;

import com.salegent.dto.ProductSaveDTO;
import com.salegent.entity.ProductImage;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;
import java.util.List;

/** 商品资料写入，已有商品的价格、库存和销售开关不在此更新。 */
@Mapper
public interface ProductEditMapper {
    @org.apache.ibatis.annotations.Update("UPDATE catalog_generation SET generation=UUID() WHERE id=1")
    int invalidateCatalog();

    void insertProduct(@Param("form") ProductSaveDTO form, @Param("images") String images);
    int updateProduct(@Param("form") ProductSaveDTO form, @Param("images") String images);
    List<String> listSkuIds(@Param("spuId") String spuId);
    void insertSku(@Param("skuId") String skuId, @Param("spuId") String spuId,
                   @Param("attributes") String attributes, @Param("position") int position,
                   @Param("status") int status);
    void updateSku(@Param("skuId") String skuId, @Param("spuId") String spuId,
                   @Param("attributes") String attributes);
    void insertPrice(@Param("skuId") String skuId, @Param("priceFen") int priceFen,
                     @Param("shippingFen") int shippingFen);
    void insertInventory(@Param("skuId") String skuId, @Param("stock") int stock);
    void insertImage(ProductImage image);
    ProductImage getImage(@Param("id") String id);
}
