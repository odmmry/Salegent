package com.salegent.interceptor;

import com.salegent.entity.Employee.Role;
import java.lang.annotation.*;

/** 显式列出获准岗位。超级管理员可以使用所有已声明的员工功能。 */
@Target({ElementType.TYPE, ElementType.METHOD})
@Retention(RetentionPolicy.RUNTIME)
public @interface StaffOnly {
    Role[] value() default {};
}
