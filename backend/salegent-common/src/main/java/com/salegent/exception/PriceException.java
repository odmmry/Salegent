package com.salegent.exception;

import lombok.Getter;

/** 区分输入错误和需要重新确认的版本冲突。 */
@Getter
public class PriceException extends RuntimeException {
    private final boolean conflict;

    public PriceException(String message) {
        this(message, false);
    }

    private PriceException(String message, boolean conflict) {
        super(message);
        this.conflict = conflict;
    }

    public static PriceException conflict() {
        return new PriceException("报价已变化，请刷新列表后重新确认", true);
    }
}
