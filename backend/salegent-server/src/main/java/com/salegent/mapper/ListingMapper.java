package com.salegent.mapper;

import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;

@Mapper
public interface ListingMapper {
    int updateSpu(@Param("id") String id, @Param("status") int status, @Param("version") int version);

    int updateSku(@Param("id") String id, @Param("status") int status, @Param("version") int version);

    void insertHistory(@Param("type") String type, @Param("id") String id,
                       @Param("status") int status, @Param("version") int version);
}
