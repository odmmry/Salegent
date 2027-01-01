package com.salegent.service;

import java.sql.SQLException;
import java.util.Locale;

/** 切换写节点窗口，旧库拒写。识别明确的只读错误，其他数据库异常沿用原有处理。 */
public final class DatabaseRole {
    private DatabaseRole() {}

    public static boolean writeFenced(SQLException error) {
        if (error == null) return false;
        return "25006".equals(error.getSQLState()) ||
                (error.getErrorCode() == 1290 && error.getMessage() != null &&
                 error.getMessage().toLowerCase(Locale.ROOT).contains("--read-only"));
    }
}
