package com.salegent.tracking;

import lombok.RequiredArgsConstructor;
import org.springframework.jdbc.core.DataClassRowMapper;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;
import java.util.List;
import java.time.Instant;
import static org.springframework.http.HttpStatus.*;

@RestController
@RequiredArgsConstructor
public class TrackingController {
    private static final DataClassRowMapper<Track> ROW = DataClassRowMapper.newInstance(Track.class);
    private final JdbcTemplate db;
    public record Receipt(String trackingNo, int revision) {}

    @GetMapping("/health")
    public String health() {
        db.queryForList("SELECT tracking_no FROM carrier_track LIMIT 1");
        return "ok";
    }

    /** 以运单号和里程碑为幂等键，并发首次通知也先锁住同一个包裹。 */
    @Transactional
    @PutMapping("/internal/v1/tracks/{number}/{stage}")
    public Track accept(@PathVariable String number, @PathVariable Track.Stage stage, @RequestBody Track.Notice notice) {
        if (!number.matches("SIM-[0-9A-F]{32}")) throw new ResponseStatusException(BAD_REQUEST);
        db.update("""
            INSERT INTO carrier_track(tracking_no,shipped_at) VALUES(?,?)
            ON DUPLICATE KEY UPDATE tracking_no=tracking_no
            """, number, notice.shippedAt());
        Track current = db.queryForObject("SELECT * FROM carrier_track WHERE tracking_no=? FOR UPDATE", ROW, number);
        Track next = current.record(stage, notice, Instant.now().getEpochSecond());
        if (next.revision() != current.revision())
            db.update("UPDATE carrier_track SET transit_at=?,delivered_at=?,revision=?,pending=TRUE WHERE tracking_no=?",
                    next.transitAt(), next.deliveredAt(), next.revision(), number);
        return next;
    }

    @GetMapping("/internal/v1/tracks/{number}")
    public Track find(@PathVariable String number) {
        return db.query("SELECT * FROM carrier_track WHERE tracking_no=?", ROW, number).stream().findFirst()
                .orElseThrow(() -> new ResponseStatusException(NOT_FOUND));
    }

    @GetMapping("/internal/v1/pending")
    public List<Track> pending(@RequestParam(defaultValue="") String after) {
        return db.query("""
            SELECT * FROM carrier_track WHERE pending=TRUE AND tracking_no > ?
            ORDER BY tracking_no LIMIT 50
            """, ROW, after);
    }

    /** 商城提交后才确认。旧版本确认迟到时，不能吞掉新的签收通知。 */
    @PostMapping("/internal/v1/receipts")
    @Transactional
    public void confirm(@RequestBody List<Receipt> batch) {
        if (batch.size() > 50) throw new ResponseStatusException(BAD_REQUEST);
        for (Receipt item : batch)
            db.update("UPDATE carrier_track SET pending=FALSE WHERE tracking_no=? AND revision=?",
                    item.trackingNo(), item.revision());
    }
}
