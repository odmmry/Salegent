package com.salegent.exception;

/** 外部核对失败，不能据此给出兼容性结论。 */
public class AgentUnavailableException extends RuntimeException {

    public AgentUnavailableException(String message, Throwable cause) {
        super(message, cause);
    }
}
