package com.salegent;

import jakarta.annotation.PostConstruct;
import jakarta.annotation.PreDestroy;
import java.lang.management.ManagementFactory;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import org.springframework.stereotype.Component;

/** Disposable builds only. Host time is used solely to align JVM counters to phases. */
@Component
class CompilerProbe {
    private final java.util.concurrent.ScheduledExecutorService logger = Executors.newSingleThreadScheduledExecutor(
            r -> Thread.ofPlatform().daemon().name("compiler-probe").unstarted(r));

    @PostConstruct void start() {
        var compiler = ManagementFactory.getCompilationMXBean();
        var collectors = ManagementFactory.getGarbageCollectorMXBeans();
        var os = (com.sun.management.OperatingSystemMXBean) ManagementFactory.getOperatingSystemMXBean();
        var vm = ManagementFactory.getPlatformMXBean(com.sun.management.HotSpotDiagnosticMXBean.class);
        int tier = Integer.parseInt(vm.getVMOption("TieredStopAtLevel").getValue());
        logger.scheduleWithFixedDelay(() -> {
            long gc = collectors.stream().mapToLong(c -> c.getCollectionTime()).sum();
            System.out.printf("checkout_jvm %d %d %d %d %d%n", System.currentTimeMillis(), tier,
                    compiler.getTotalCompilationTime(), gc, os.getProcessCpuTime()/1000000);
        },0,5,TimeUnit.SECONDS);
    }

    @PreDestroy void stop() { logger.shutdownNow(); }
}
