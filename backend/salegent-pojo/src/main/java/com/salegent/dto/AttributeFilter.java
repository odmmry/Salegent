package com.salegent.dto;

/** 只接受结构化条件，路径、类型和比较方式由服务端按品类解析。 */
public record AttributeFilter(String field, String operator, Object value) {}
