package com.ssafy.b205.backend.chat.application;

import com.ssafy.b205.backend.chat.domain.entity.ChatSession;
import com.ssafy.b205.backend.chat.domain.entity.ChatTopicType;
import com.ssafy.b205.backend.chat.domain.repository.ChatSessionPersonaRepository;
import com.ssafy.b205.backend.chat.domain.repository.ChatSessionRepository;
import com.ssafy.b205.backend.infra.client.fastai.FastAiGateway;
import com.ssafy.b205.backend.infra.client.fastai.FastAiProperties;
import com.ssafy.b205.backend.infra.mongo.chat.ChatMessageRepository;
import com.ssafy.b205.backend.infra.sse.SseEmitterRegistry;
import com.ssafy.b205.backend.persona.domain.repository.PersonaRepository;
import com.ssafy.b205.backend.user.domain.entity.User;
import com.ssafy.b205.backend.user.domain.repository.UserRepository;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.boot.test.system.CapturedOutput;
import org.springframework.boot.test.system.OutputCaptureExtension;
import org.springframework.http.codec.ServerSentEvent;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.transaction.PlatformTransactionManager;
import reactor.core.publisher.Flux;

import java.util.Optional;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.argThat;
import static org.mockito.Mockito.timeout;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

@ExtendWith(MockitoExtension.class)
class ChatServiceStreamSaveTest {

    @Mock ChatSessionRepository sessionRepo;
    @Mock ChatSessionPersonaRepository cspRepo;
    @Mock ChatMessageRepository msgRepo;
    @Mock PersonaRepository personaRepo;
    @Mock UserRepository userRepository;
    @Mock FastAiGateway gateway;
    @Mock PlatformTransactionManager txManager;

    private final String userUuid = UUID.randomUUID().toString();
    private ChatServiceImpl service;

    @BeforeEach
    void setUp() {
        service = serviceWarningAfter(10_000);
        when(userRepository.findByUuidAndDeletedAtIsNull(any())).thenReturn(Optional.of(User.builder().id(1).build()));
        when(sessionRepo.findByUuidAndDeletedAtIsNull(any())).thenAnswer(inv -> {
            ChatSession s = ChatSession.createWithUuid(1, inv.getArgument(0), ChatTopicType.CUSTOM, "t", null, null);
            ReflectionTestUtils.setField(s, "id", 10);
            return Optional.of(s);
        });
    }

    private ChatServiceImpl serviceWarningAfter(int readyWarnAfterMs) {
        return new ChatServiceImpl(sessionRepo, cspRepo, msgRepo, personaRepo,
                userRepository, gateway, new SseEmitterRegistry(), txManager,
                new FastAiProperties("http://localhost", 1000, 5000, 5000, readyWarnAfterMs));
    }

    @Test
    @DisplayName("ready가 오지 않는 스트림 5개가 열려 있어도 AI 메시지 저장이 밀리지 않는다")
    void savesMessageWhileOtherStreamsWaitForReady() {
        when(gateway.stream(anyString())).thenReturn(Flux.never());
        for (int i = 0; i < 5; i++) {
            service.streamAssistant(userUuid, UUID.randomUUID(), "dev-" + i, null);
        }

        when(gateway.stream(anyString())).thenReturn(Flux.just(
                ServerSentEvent.<String>builder().event("message").id("1").data("{\"content\":\"hello\"}").build()));
        service.streamAssistant(userUuid, UUID.randomUUID(), "dev-6", null);

        verify(msgRepo, timeout(2000)).save(argThat(doc -> "hello".equals(doc.getContent())));
    }

    @Test
    @ExtendWith(OutputCaptureExtension.class)
    @DisplayName("ready가 기준 시간 안에 오지 않은 스트림만 경고를 남긴다")
    void warnsOnlyWhenReadyIsLate(CapturedOutput output) throws InterruptedException {
        service = serviceWarningAfter(100);
        UUID ready = UUID.randomUUID();
        UUID late = UUID.randomUUID();
        when(gateway.stream(anyString())).thenReturn(Flux.concat(
                Flux.just(ServerSentEvent.<String>builder().event("ready").id("0").data("{}").build()), Flux.never()));
        service.streamAssistant(userUuid, ready, "dev-1", null);
        when(gateway.stream(anyString())).thenReturn(Flux.never());
        service.streamAssistant(userUuid, late, "dev-2", null);

        Thread.sleep(500); // 경고 기준 100ms를 넉넉히 지난다

        assertThat(output.getOut().lines().filter(line -> line.contains("ChatSvc-W31")))
                .anyMatch(line -> line.contains(late.toString()))
                .noneMatch(line -> line.contains(ready.toString()));
    }
}
