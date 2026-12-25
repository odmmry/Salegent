package com.salegent.mapper;

import com.salegent.entity.Employee;
import org.apache.ibatis.annotations.*;
import java.util.List;

@Mapper
public interface EmployeeMapper {
    @Select("SELECT * FROM employee WHERE username=#{username}")
    Employee login(@Param("username") String username);

    @Select("SELECT id,username,role,enabled,token_version FROM employee WHERE id=#{id}")
    Employee find(@Param("id") long id);

    @Select("SELECT id,username,role,enabled FROM employee ORDER BY id")
    List<Employee> list();

    @Insert("INSERT INTO employee(username,password_hash,role) VALUES(#{username},#{passwordHash},#{role})")
    void insert(Employee employee);

    @Update("UPDATE employee SET role=#{role}, enabled=#{enabled}, token_version=token_version+1 WHERE id=#{id} AND role!='ADMIN'")
    int change(@Param("id") long id, @Param("role") Employee.Role role, @Param("enabled") boolean enabled);

    @Update("UPDATE employee SET password_hash=#{hash}, token_version=token_version+1 " +
            "WHERE id=#{id} AND enabled=1 AND token_version=#{version}")
    int password(@Param("id") long id, @Param("version") long version, @Param("hash") String hash);

    @Update("UPDATE employee SET token_version=token_version+1 WHERE id=#{id} AND token_version=#{version}")
    int logout(@Param("id") long id, @Param("version") long version);
}
