package com.ssafy.b205.backend.infra.sse;

import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.test.web.servlet.MvcResult;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.servlet.mvc.method.annotation.SseEmitter;

import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;

class SseEmitterRegistryTest {

    private final SseEmitterRegistry registry = new SseEmitterRegistry();

    @Test
    @DisplayName("디바이스 단위 create/get/remove 동작 및 onCompletion 클린업을 보장한다")
    void registerAndCleanup() throws Exception {
        UUID sessionId = UUID.randomUUID();
        String deviceId = "dev-1";

        SseEmitter emitter = registry.create(sessionId, deviceId, null);
        assertThat(registry.get(sessionId, deviceId)).isSameAs(emitter);

        finish(emitter);

        assertThat(registry.get(sessionId, deviceId)).isNull();
    }

    @Test
    @DisplayName("같은 키로 다시 연결한 뒤 이전 연결이 끝나도 새 emitter가 남는다")
    void oldConnectionDoesNotRemoveNewEmitter() throws Exception {
        UUID sessionId = UUID.randomUUID();
        SseEmitter old = registry.create(sessionId, "dev-1", null);
        SseEmitter reconnected = registry.create(sessionId, "dev-1", null);

        finish(old);
        assertThat(registry.get(sessionId, "dev-1")).isSameAs(reconnected);

        finish(reconnected);
        assertThat(registry.get(sessionId, "dev-1")).isNull();
    }

    /** onCompletion은 서블릿 컨테이너가 비동기 요청을 끝낼 때 불린다. 컨트롤러가 돌려준 상황을 만들어 끝까지 진행한다. */
    private static void finish(SseEmitter emitter) throws Exception {
        MvcResult result = MockMvcBuilders.standaloneSetup(new EmitterController(emitter)).build()
                .perform(get("/stream")).andReturn();
        emitter.complete();
        result.getRequest().getAsyncContext().complete();
    }

    @RestController
    private record EmitterController(SseEmitter emitter) {
        @GetMapping("/stream")
        SseEmitter stream() {
            return emitter;
        }
    }
}
