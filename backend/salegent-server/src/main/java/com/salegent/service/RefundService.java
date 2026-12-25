package com.salegent.service;

import com.salegent.dto.RefundDTO;
import com.salegent.vo.RefundVO;
import com.salegent.vo.RefundOptionsVO;
import java.util.List;

public interface RefundService {
    enum Decision { APPROVE, REJECT, RECEIVE, RESHIP }
    List<RefundVO> list(Long owner);
    RefundOptionsVO options(long owner, String order);
    RefundVO apply(long owner, String order, RefundDTO request);
    RefundVO sendBack(long owner, String order, String id);
    RefundVO review(String order, String id, Decision decision);
    RefundVO exchangeAction(long owner, String order, String id, boolean confirm);
    void settle(String order, String id, String receipt);
}
