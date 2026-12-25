package com.salegent.exception;

/** 商品不存在或不适用于当前操作。 */
public class ProductNotFoundException extends RuntimeException {

    public ProductNotFoundException(String message) {
        super(message);
    }
}
