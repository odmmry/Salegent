package com.salegent.handler;

import com.salegent.exception.AgentUnavailableException;
import com.salegent.exception.PriceException;
import org.springframework.http.ResponseEntity;
import org.springframework.http.converter.HttpMessageNotReadableException;
import com.salegent.exception.ProductNotFoundException;
import com.salegent.result.Result;
import lombok.extern.slf4j.Slf4j;
import org.springframework.http.HttpStatus;
import org.springframework.web.server.ResponseStatusException;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.method.annotation.MethodArgumentTypeMismatchException;

/** 统一业务异常响应，保留 HTTP 状态码以便客户端区分故障类型。 */
@RestControllerAdvice
@Slf4j
public class GlobalExceptionHandler {

    @ExceptionHandler
    public ResponseEntity<Result<Void>> handleStatus(ResponseStatusException ex) {
        return ResponseEntity.status(ex.getStatusCode()).body(Result.error(ex.getReason()));
    }


    @ExceptionHandler
    @ResponseStatus(HttpStatus.NOT_FOUND)
    public Result<Void> handleNotFound(ProductNotFoundException ex) {
        return Result.error(ex.getMessage());
    }

    @ExceptionHandler
    @ResponseStatus(HttpStatus.BAD_REQUEST)
    public Result<Void> handleInvalidParameter(MethodArgumentTypeMismatchException ex) {
        return Result.error("参数格式错误 " + ex.getName());
    }

    @ExceptionHandler
    @ResponseStatus(HttpStatus.SERVICE_UNAVAILABLE)
    public Result<Void> handleAgentFailure(AgentUnavailableException ex) {
        log.error("软件核对服务调用失败", ex);
        return Result.error(ex.getMessage());
    }

    @ExceptionHandler
    public ResponseEntity<Result<Void>> handlePrice(PriceException ex) {
        HttpStatus status = ex.isConflict() ? HttpStatus.CONFLICT : HttpStatus.BAD_REQUEST;
        return ResponseEntity.status(status).body(Result.error(ex.getMessage()));
    }

    // 1290 也可能由其他服务器选项触发，不能把所有 SQL 故障都伪装成切主。
    @ExceptionHandler(org.springframework.jdbc.UncategorizedSQLException.class)
    public ResponseEntity<Result<Void>> uncategorized(org.springframework.jdbc.UncategorizedSQLException ex) {
        if (com.salegent.service.DatabaseRole.writeFenced(ex.getSQLException())) return databaseUnavailable();
        throw ex;
    }

    // 连接池耗尽可发生在事务开始或身份读取阶段。不要将内部 JDBC 异常直接返回给顾客。
    @ExceptionHandler({org.springframework.dao.DataAccessResourceFailureException.class,
            org.springframework.dao.TransientDataAccessResourceException.class,
            org.springframework.dao.PessimisticLockingFailureException.class,
            java.sql.SQLTransientConnectionException.class, java.sql.SQLRecoverableException.class,
            java.sql.SQLNonTransientConnectionException.class,
            org.springframework.transaction.CannotCreateTransactionException.class})
    public ResponseEntity<Result<Void>> databaseUnavailable() {
        return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE).header("Retry-After", "2")
                .body(Result.error("商城暂时繁忙。如已提交，请先核对操作结果。"));
    }

    // 连接在提交或回滚中断开，不能承诺写入成功或失败。由客户端按业务编号核对。
    @ExceptionHandler(org.springframework.transaction.TransactionSystemException.class)
    public ResponseEntity<Result<Void>> uncertainCommit(org.springframework.transaction.TransactionSystemException ex) {
        log.warn("transaction_outcome_unknown ({})", ex.getMostSpecificCause().getClass().getSimpleName());
        return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE).header("Retry-After", "2")
                .body(Result.error("事务结果暂时无法确认，请核对原操作后再继续。"));
    }

    @ExceptionHandler(HttpMessageNotReadableException.class)
    @ResponseStatus(HttpStatus.BAD_REQUEST)
    public Result<Void> handleUnreadableBody() {
        return Result.error("请求内容格式错误");
    }

    @ExceptionHandler(org.springframework.dao.DuplicateKeyException.class)
    @ResponseStatus(HttpStatus.CONFLICT)
    public Result<Void> duplicate() {
        return Result.error("记录编号已存在，请检查商品和配置编号");
    }

    @ExceptionHandler(org.springframework.web.multipart.MaxUploadSizeExceededException.class)
    @ResponseStatus(HttpStatus.PAYLOAD_TOO_LARGE)
    public Result<Void> tooLarge() {
        return Result.error("图片过大，单张最大 2 MB");
    }
}
