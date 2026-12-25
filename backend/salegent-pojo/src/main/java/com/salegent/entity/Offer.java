package com.salegent.entity;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

/** SKU 报价和库存，金额单位为分。 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class Offer {

    private int priceFen;
    private int shippingFen;
    private int onHand;
    private int reserved;
}
