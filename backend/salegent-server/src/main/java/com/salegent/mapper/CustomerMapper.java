package com.salegent.mapper;

import com.salegent.entity.Customer;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;

@Mapper
public interface CustomerMapper {
    void insert(Customer customer);
    Customer findByUsername(@Param("username") String username);
    boolean revoked(@Param("id") String id);
    void revoke(@Param("id") String id, @Param("expires") long expires);
    void cleanExpired(@Param("now") long now);
}
