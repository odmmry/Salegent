package com.salegent.service.impl;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.salegent.entity.CartRow;
import com.salegent.entity.SpecField;
import com.salegent.mapper.CartMapper;
import com.salegent.service.CartService;
import com.salegent.vo.CartVO;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.server.ResponseStatusException;
import java.io.*;
import java.util.*;

import static org.springframework.http.HttpStatus.*;

/** 加购不预占库存。每次返回购物车时，按当时可售状态和含运费单价重新计算。 */
@Service
@Profile("mysql")
@RequiredArgsConstructor
public class CartServiceImpl implements CartService {
    private final CartMapper mapper;
    private final ObjectMapper json;

    @Override
    public CartVO list(long customerId) {
        List<CartVO.Item> items = new ArrayList<>();
        int count = 0, payable = 0;
        long total = 0;
        for (CartRow row : mapper.list(customerId)) {
            String issue = null;
            if (!row.isListed()) issue = "已下架";
            else if (row.getAvailable() == 0) issue = "暂时缺货";
            else if (row.getQuantity() > row.getAvailable()) issue = "库存不足，仅剩 " + row.getAvailable() + " 件";
            count += row.getQuantity();
            if (issue == null) {
                payable += row.getQuantity();
                total += row.getUnitFen() * row.getQuantity();
            }
            items.add(new CartVO.Item(row.getSkuId(), row.getName(), row.getImage(), specs(row),
                    row.getQuantity(), row.isListed() ? row.getAvailable() : 0, row.getUnitFen(), issue));
        }
        return new CartVO(items, count, payable, total);
    }

    /** 先原子累加，再核对累加后的数量。超出可售库存时回滚本次写入。 */
    @Transactional
    public CartVO add(long customerId, String skuId) {
        return add(customerId, skuId, null);
    }

    @Override
    @Transactional
    public CartVO add(long customerId, String skuId, Long expectedUnitFen) {
        return add(customerId, skuId, expectedUnitFen, null);
    }

    /** 共享锁保持到写入完成，阻止检查与加购之间发生改版或改价。仍从数据库读取实际金额。 */
    @Override
    @Transactional
    public CartVO add(long customerId, String skuId, Long expectedUnitFen, Integer expectedContentVersion) {
        if (expectedContentVersion != null) {
            var current = mapper.lockContentVersion(skuId);
            if (current == null) throw new ResponseStatusException(NOT_FOUND, "商品配置不存在");
            if (!current.equals(expectedContentVersion)) {
                throw new ResponseStatusException(CONFLICT, "商品资料已更新，请重新核对配置后再加购");
            }
        }
        if (mapper.add(customerId, skuId) == 0) throw new ResponseStatusException(NOT_FOUND, "商品配置不存在");
        CartVO cart = list(customerId);
        CartVO.Item added = cart.items().stream().filter(i -> i.skuId().equals(skuId)).findFirst()
                .orElseThrow(() -> new ResponseStatusException(CONFLICT, "商品资料不完整"));
        if (added.issue() != null) throw new ResponseStatusException(CONFLICT, added.issue());
        if (expectedUnitFen != null && added.unitFen() != expectedUnitFen) {
            throw new ResponseStatusException(CONFLICT, "价格已变化，请重新确认最新报价");
        }
        return cart;
    }

    @Transactional
    public CartVO subtract(long customerId, String skuId) {
        if (mapper.subtract(customerId, skuId) == 0)
            throw new ResponseStatusException(CONFLICT, "数量已变化，请刷新购物车");
        return list(customerId);
    }

    @Transactional
    public CartVO remove(long customerId, String skuId) {
        mapper.remove(customerId, skuId);
        return list(customerId);
    }

    private String specs(CartRow row) {
        try {
            var attributes = json.readValue(row.getAttributes(), new TypeReference<Map<String,String>>() {});
            var fields = json.readValue(row.getFields(), SpecField[].class);
            StringJoiner summary = new StringJoiner(" · ");
            for (SpecField field : fields) {
                String value = attributes.get(field.getKey());
                if (value != null && !value.isBlank()) summary.add("BOOLEAN".equals(field.getDataType())
                        ? field.getLabel() + ("true".equals(value) ? "支持" : "不支持") : value + field.getUnit());
            }
            return summary.toString();
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }
}
