package com.salegent.task;

import com.salegent.mapper.CartMapper;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Transactional;

/** 以首次写入为起点保留至少 24 小时，重试不续期。分批删除，避免一次锁住大量历史记录。 */
@Component
@Profile("mysql")
@RequiredArgsConstructor
public class CartReceiptCleanup {
    private final CartMapper carts;

    @Scheduled(initialDelay = 60000, fixedDelay = 2000)
    @Transactional(isolation = Isolation.READ_COMMITTED)
    public void purge() {
        carts.purgeAddReceipts();
    }
}
