package com.salegent.service.impl;

import com.salegent.dto.ListingDTO;
import com.salegent.mapper.ListingMapper;
import com.salegent.service.ListingService;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.server.ResponseStatusException;

@Service
@Profile("mysql")
@RequiredArgsConstructor
public class ListingServiceImpl implements ListingService {

    private final ListingMapper mapper;

    /** 状态、版本与变更记录在同一事务内提交。冲突后必须重新确认。 */
    @Override
    @Transactional
    public void change(Target type, String id, ListingDTO request) {
        Integer status = request.getStatus();
        Integer version = request.getVersion();
        if (status == null || (status != 0 && status != 1) || version == null || version < 1) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "上下架状态或版本无效");
        }
        int rows = type == Target.SPU
                ? mapper.updateSpu(id, status, version)
                : mapper.updateSku(id, status, version);
        if (rows != 1) {
            throw new ResponseStatusException(HttpStatus.CONFLICT, "商品已变更或不存在，请刷新后重新确认");
        }
        mapper.insertHistory(type.name(), id, status, version);
    }
}
