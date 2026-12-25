package com.salegent.utils;

import java.util.Map;

/** 商品参数与报价共用的非负整数字段校验。 */
public final class FieldUtils {
    private FieldUtils() {}

    public static int number(Map<String, String> row, String key) {
        int value = Integer.parseInt(row.get(key));
        if (value < 0) {
            throw new IllegalArgumentException(key + " 不能为负数");
        }
        return value;
    }

}
