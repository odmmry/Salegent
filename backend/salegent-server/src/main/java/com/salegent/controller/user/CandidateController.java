package com.salegent.controller.user;

import com.salegent.result.Result;
import com.salegent.dto.ProductSearchDTO;
import com.salegent.dto.ProductRankingDTO;
import com.salegent.vo.ProductRankingVO;
import com.salegent.service.impl.CandidateService;
import com.salegent.vo.CandidatePageVO;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Profile;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;
import org.springframework.http.HttpStatus;
import java.util.List;

@Profile("mysql")
@RestController
@RequestMapping("/api/user/product")
@RequiredArgsConstructor
public class CandidateController {
    private final CandidateService service;

    @GetMapping("/candidates")
    public Result<CandidatePageVO> candidates(@RequestParam(required=false) String after,
            @RequestParam(required=false) String category, @RequestParam(required=false) Long budgetFen,
            @RequestParam(required=false) List<String> ids, @RequestParam(required=false) String brand) {
        return search(new ProductSearchDTO(category,List.of(),after,budgetFen,ids,brand));
    }

    @GetMapping("/schema")
    public Result<List<CandidateService.CategorySchema>> schema() {
        return Result.success(service.schemas());
    }

    @PostMapping("/ranking")
    public Result<ProductRankingVO> rank(@RequestBody ProductRankingDTO query) {
        if (query.category() == null || query.category().isBlank() || query.category().length() > 48
                || (query.brand() != null && (query.brand().isBlank() || query.brand().length() > 100))
                || (query.budgetFen() != null && query.budgetFen() < 0)) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST);
        }
        return Result.success(service.rank(query));
    }

    @PostMapping("/search")
    public Result<CandidatePageVO> search(@RequestBody ProductSearchDTO query) {
        String after = query.after(), category = query.category();
        Long budgetFen = query.budgetFen();
        var ids = query.ids();
        if ((after != null && after.length() > 64) || (category != null && category.length() > 48)
                || (query.brand() != null && (query.brand().isBlank() || query.brand().length() > 100))
                || (budgetFen != null && budgetFen < 0) || (ids != null && (ids.isEmpty() || ids.size() > 64
                || ids.stream().anyMatch(id -> id == null || id.isBlank() || id.length() > 64)))) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST);
        }
        return Result.success(service.page(after, category, budgetFen, ids, query.filters(), query.brand()));
    }
}
