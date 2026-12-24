package com.ssafy.b205.backend.chat.application;

import com.ssafy.b205.backend.chat.adapter.web.dto.request.AppendMessageRequest;
import com.ssafy.b205.backend.chat.adapter.web.dto.request.CreateSessionRequest;
import com.ssafy.b205.backend.chat.domain.entity.ChatTopicType;
import com.ssafy.b205.backend.config.JpaConfig;
import com.ssafy.b205.backend.infra.client.fastai.FastAiClientConfig;
import com.ssafy.b205.backend.infra.client.fastai.FastAiGateway;
import com.ssafy.b205.backend.infra.mongo.chat.ChatMessageDoc;
import com.ssafy.b205.backend.infra.mongo.chat.ChatMessageRepository;
import com.ssafy.b205.backend.infra.sse.SseEmitterRegistry;
import com.ssafy.b205.backend.support.error.AppException;
import com.ssafy.b205.backend.support.error.ErrorCode;
import com.ssafy.b205.backend.user.domain.repository.UserRepository;
import com.zaxxer.hikari.HikariDataSource;
import okhttp3.mockwebserver.Dispatcher;
import okhttp3.mockwebserver.MockResponse;
import okhttp3.mockwebserver.MockWebServer;
import okhttp3.mockwebserver.RecordedRequest;
import okhttp3.mockwebserver.SocketPolicy;
import org.assertj.core.api.ThrowableAssert.ThrowingCallable;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.EnumSource;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.jdbc.AutoConfigureTestDatabase;
import org.springframework.boot.test.autoconfigure.orm.jpa.DataJpaTest;
import org.springframework.context.annotation.Import;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.transaction.CannotCreateTransactionException;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;

import javax.sql.DataSource;
import java.io.IOException;
import java.sql.Connection;
import java.sql.SQLException;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.Function;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatCode;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * 실제 트랜잭션 매니저와 @Transactional 프록시, 크기 1짜리 Hikari 풀(H2), 가짜 AI 서버로
 * 채팅 요청이 AI 응답을 기다리는 동안 DB 커넥션을 쥐고 있는지 확인한다. MongoDB 저장소만 목이다.
 */
@DataJpaTest(properties = {
        "spring.datasource.url=jdbc:h2:mem:chat-boundary;MODE=PostgreSQL;DB_CLOSE_DELAY=-1;DATABASE_TO_LOWER=TRUE",
        "spring.datasource.hikari.maximum-pool-size=1",
        "spring.datasource.hikari.connection-timeout=500",
        "spring.sql.init.schema-locations=classpath:connection-boundary-schema.sql",
        "fastai.connect-timeout-ms=1000",
        "fastai.read-timeout-ms=600000",
        "fastai.call-timeout-ms=3000"
})
@AutoConfigureTestDatabase(replace = AutoConfigureTestDatabase.Replace.NONE)
@Transactional(propagation = Propagation.NOT_SUPPORTED) // 테스트 자체가 커넥션을 쥐지 않게 한다
@Import({JpaConfig.class, ChatServiceImpl.class, FastAiClientConfig.class, FastAiGateway.class, SseEmitterRegistry.class})
class ChatServiceConnectionBoundaryTest {

    enum Call { CREATE_SESSION, FIRST_MESSAGE, NEXT_MESSAGE, INTERRUPT, RESUME, CHANGE_PACE }

    private static final MockWebServer AI = new MockWebServer();
    private static final List<String> aiRequests = new CopyOnWriteArrayList<>();
    private static volatile Function<String, MockResponse> aiBehavior;

    static {
        AI.setDispatcher(new Dispatcher() {
            @Override
            public MockResponse dispatch(RecordedRequest request) {
                aiRequests.add(request.getPath() + " " + request.getBody().readUtf8());
                return aiBehavior.apply(request.getPath());
            }
        });
    }

    @DynamicPropertySource
    static void aiServer(DynamicPropertyRegistry registry) throws IOException {
        AI.start(); // 임의 포트
        registry.add("fastai.base-url", () -> "http://localhost:" + AI.getPort());
    }

    @AfterAll
    static void stopAi() throws IOException {
        AI.shutdown();
    }

    @Autowired ChatService chatService;
    @Autowired UserRepository userRepository;
    @Autowired JdbcTemplate jdbc;
    @Autowired DataSource dataSource;
    @MockitoBean ChatMessageRepository msgRepo;

    private static final OffsetDateTime OLD = OffsetDateTime.parse("2025-01-01T00:00:00Z");
    private final UUID userUuid = UUID.randomUUID();
    private final UUID sessionUuid = UUID.randomUUID();
    private final CountDownLatch releaseAi = new CountDownLatch(1);

    @BeforeEach
    void setUp() {
        aiRequests.clear();
        aiBehavior = path -> ok();
        jdbc.update("insert into users(id, uuid, email, nickname, status, created_at, updated_at) values (1, ?, 'u@example.com', 'u', 'ACTIVE', now(), now())", userUuid);
        jdbc.update("insert into personas(id, code) values (1, 'Minji'), (2, 'Taeo')");
        jdbc.update("insert into user_personas(user_id, persona_id, enabled) values (1, 1, true), (1, 2, true)");
        jdbc.update("insert into chat_sessions(id, uuid, user_id, topic_type, title, created_at, updated_at) values (1000, ?, 1, 'CUSTOM', 't', ?, ?)", sessionUuid, OLD, OLD);
        jdbc.update("insert into chat_session_personas(session_id, persona_id) values (1000, 1), (1000, 2)");
        when(msgRepo.save(any(ChatMessageDoc.class))).thenAnswer(inv -> {
            ReflectionTestUtils.setField((Object) inv.getArgument(0), "id", "msg-1");
            return inv.getArgument(0);
        });
        when(msgRepo.countBySessionUuidAndRole(any(), anyString())).thenReturn(2L);
    }

    @AfterEach
    void cleanUp() {
        releaseAi.countDown();
        for (String table : List.of("chat_session_personas", "chat_sessions", "user_personas", "personas", "users")) {
            jdbc.update("delete from " + table);
        }
    }

    @ParameterizedTest(name = "{0}")
    @EnumSource(Call.class)
    @DisplayName("AI 응답을 기다리는 동안 DB 커넥션을 쥐지 않아 다른 조회가 바로 된다")
    void otherQueriesWorkWhileWaitingForAi(Call call) throws Exception {
        CountDownLatch aiReached = new CountDownLatch(1);
        aiBehavior = path -> {
            aiReached.countDown();
            await(releaseAi);
            return ok();
        };

        CompletableFuture<Void> chat = CompletableFuture.runAsync(() -> invoke(call));
        assertThat(aiReached.await(5, TimeUnit.SECONDS)).as("AI 서버에 요청 도착").isTrue();

        int activeWhileWaiting = dataSource.unwrap(HikariDataSource.class).getHikariPoolMXBean().getActiveConnections();
        try {
            assertThatCode(() -> userRepository.existsByEmailIgnoreCaseAndDeletedAtIsNull("u@example.com"))
                    .as("채팅 요청이 AI를 기다리는 동안의 다른 DB 조회")
                    .doesNotThrowAnyException();
            assertThat(activeWhileWaiting).as("AI 대기 중 사용 중인 커넥션 수").isZero();
        } finally {
            releaseAi.countDown();
        }
        chat.get(5, TimeUnit.SECONDS);
    }

    @Test
    @DisplayName("세션 생성이 성공하면 AI에 알린 UUID와 같은 세션과 페르소나 스냅샷이 남는다")
    void createSessionPersistsAfterAiStart() {
        var res = createSession();

        assertThat(res.getPersonas()).containsExactly("Minji", "Taeo");
        assertThat(res.getCreatedAt()).isNotNull();
        assertThat(aiRequests).singleElement().asString().startsWith("/start ").contains(res.getSessionUuid().toString());
        Integer id = jdbc.queryForObject("select id from chat_sessions where uuid = ?", Integer.class, res.getSessionUuid());
        assertThat(jdbc.queryForObject("select count(*) from chat_session_personas where session_id = ?", Integer.class, id)).isEqualTo(2);
    }

    @Test
    @DisplayName("세션 생성 중 AI 호출이 실패하면 세션 행이 남지 않는다")
    void createSessionLeavesNothingWhenAiFails() {
        aiBehavior = path -> new MockResponse().setResponseCode(500);

        assertThatThrownBy(this::createSession).isInstanceOf(AppException.class)
                .hasFieldOrPropertyWithValue("code", ErrorCode.INTERNAL_ERROR);

        assertThat(aiRequests).singleElement().asString().startsWith("/start ");
        assertThat(jdbc.queryForObject("select count(*) from chat_sessions", Integer.class)).isEqualTo(1); // 준비해 둔 1건뿐
        assertThat(jdbc.queryForObject("select count(*) from chat_session_personas", Integer.class)).isEqualTo(2);
    }

    @Test
    @DisplayName("AI 세션을 만든 뒤 DB 저장이 실패하면 AI에 STOP을 보내고 원래 예외를 돌려준다")
    void createSessionStopsAiSessionWhenDbWriteFails() {
        aiBehavior = path -> {
            if (path.equals("/start")) {
                removePersonaBeforeWrite();
            }
            return ok();
        };

        assertThatThrownBy(this::createSession).isInstanceOf(DataIntegrityViolationException.class);

        assertStoppedStartedSession();
        assertThat(jdbc.queryForObject("select count(*) from chat_sessions", Integer.class)).isEqualTo(1); // 준비해 둔 1건뿐
    }

    @Test
    @DisplayName("보상 STOP까지 실패해도 원래 DB 예외를 가리지 않는다")
    void createSessionKeepsDbErrorWhenStopFails() {
        aiBehavior = path -> {
            if (path.equals("/start")) {
                removePersonaBeforeWrite();
                return ok();
            }
            return new MockResponse().setResponseCode(500);
        };

        assertThatThrownBy(this::createSession).isInstanceOf(DataIntegrityViolationException.class);

        assertStoppedStartedSession();
    }

    @Test
    @DisplayName("AI 세션을 만든 뒤 커넥션을 얻지 못해도 AI에 STOP을 보낸다")
    void createSessionStopsAiSessionWhenNoConnection() throws Exception {
        AtomicReference<Connection> held = new AtomicReference<>();
        aiBehavior = path -> {
            if (path.equals("/start")) {
                held.set(takeOnlyConnection());
            }
            return ok();
        };
        try {
            assertThatThrownBy(this::createSession).isInstanceOf(CannotCreateTransactionException.class);
        } finally {
            held.get().close();
        }

        assertStoppedStartedSession();
    }

    @Test
    @DisplayName("오류 응답 문구에 AI 서비스 주소나 예외 클래스 이름이 없다")
    void errorMessagesHideInternals() {
        String address = "localhost:" + AI.getPort();
        for (MockResponse failure : List.of(
                new MockResponse().setResponseCode(500),
                new MockResponse().setSocketPolicy(SocketPolicy.NO_RESPONSE))) { // 제한 시간 초과
            aiBehavior = path -> failure.clone();
            when(msgRepo.countBySessionUuidAndRole(any(), anyString())).thenReturn(2L);
            assertFixedMessage(this::createSession, "AI 서비스 세션 생성 실패", address);
            assertFixedMessage(() -> append("hi"), "AI 서비스 입력 전달 실패", address);
            when(msgRepo.countBySessionUuidAndRole(any(), anyString())).thenReturn(1L);
            assertFixedMessage(() -> append("hi"), "AI 서비스 세션 시작 실패", address);
        }
    }

    @Test
    @DisplayName("메시지 전송 중 AI 호출이 실패하면 사용자 메시지는 남고 updated_at은 그대로다")
    void appendKeepsMessageButNotTouchWhenAiFails() {
        aiBehavior = path -> new MockResponse().setResponseCode(500);

        assertThatThrownBy(() -> append("hi")).isInstanceOf(AppException.class)
                .hasFieldOrPropertyWithValue("code", ErrorCode.INTERNAL_ERROR);

        verify(msgRepo, times(1)).save(any());
        assertThat(updatedAt()).isEqualTo(OLD.toInstant());
        assertThat(aiRequests).as("500은 세션 재생성 대상이 아니다").singleElement().asString().startsWith("/input ");
    }

    @Test
    @DisplayName("메시지 전송이 성공하면 updated_at을 갱신한다")
    void appendTouchesUpdatedAt() {
        append("hi");
        assertThat(updatedAt()).isAfter(OLD.toInstant());
    }

    @Test
    @DisplayName("/input이 404면 /start로 AI 세션을 다시 만들어 메시지를 전달한다")
    void recreatesAiSessionWhenInputReturns404() {
        aiBehavior = path -> path.equals("/input") ? new MockResponse().setResponseCode(404) : ok();

        assertThat(append("다시").getMessageId()).isEqualTo("msg-1");

        assertThat(aiRequests).hasSize(2);
        assertThat(aiRequests.get(0)).startsWith("/input ");
        assertThat(aiRequests.get(1)).startsWith("/start ")
                .contains(sessionUuid.toString(), "\"다시\"", "Minji", "Taeo");
        verify(msgRepo, times(1)).save(any());
        assertThat(updatedAt()).isAfter(OLD.toInstant());
    }

    @Test
    @DisplayName("다시 만드는 /start도 실패하면 더 시도하지 않고 오류를 돌려준다")
    void recreatesOnlyOnce() {
        aiBehavior = path -> new MockResponse().setResponseCode(404);

        assertThatThrownBy(() -> append("다시")).isInstanceOf(AppException.class)
                .hasFieldOrPropertyWithValue("code", ErrorCode.INTERNAL_ERROR);

        assertThat(aiRequests).extracting(r -> r.substring(0, r.indexOf(' '))).containsExactly("/input", "/start");
        verify(msgRepo, times(1)).save(any());
    }

    private static void assertFixedMessage(ThrowingCallable call, String expected, String address) {
        assertThatThrownBy(call).isInstanceOf(AppException.class)
                .hasFieldOrPropertyWithValue("code", ErrorCode.INTERNAL_ERROR)
                .hasMessage(expected)
                .message().doesNotContain("Exception", "http", address);
    }

    /** /start로 만든 세션과 같은 UUID로 STOP이 한 번 갔는지 확인한다. */
    private static void assertStoppedStartedSession() {
        assertThat(aiRequests).hasSize(2);
        assertThat(aiRequests.get(0)).startsWith("/start ");
        String startedUuid = aiRequests.get(0).replaceAll(".*\"session_id\":\"([^\"]+)\".*", "$1");
        assertThat(UUID.fromString(startedUuid)).isNotNull();
        assertThat(aiRequests.get(1)).startsWith("/control ").contains(startedUuid, "\"STOP\"");
    }

    /** 페르소나를 읽은 뒤 저장하기 전에 행이 사라진 상황을 만든다. 세션-페르소나 저장이 외래키에서 실패한다. */
    private void removePersonaBeforeWrite() {
        jdbc.update("delete from chat_session_personas");
        jdbc.update("delete from user_personas");
        jdbc.update("delete from personas where id = 2");
    }

    private Connection takeOnlyConnection() {
        try {
            return dataSource.getConnection();
        } catch (SQLException e) {
            throw new IllegalStateException(e);
        }
    }

    private void invoke(Call call) {
        switch (call) {
            case CREATE_SESSION -> createSession();
            case FIRST_MESSAGE -> {
                when(msgRepo.countBySessionUuidAndRole(any(), anyString())).thenReturn(1L);
                append("hi");
            }
            case NEXT_MESSAGE -> append("hi");
            case INTERRUPT -> chatService.interrupt(userUuid.toString(), sessionUuid);
            case RESUME -> chatService.resume(userUuid.toString(), sessionUuid);
            case CHANGE_PACE -> chatService.changePace(userUuid.toString(), sessionUuid, 1000);
        }
    }

    private com.ssafy.b205.backend.chat.adapter.web.dto.response.CreateSessionResponse createSession() {
        CreateSessionRequest req = new CreateSessionRequest();
        ReflectionTestUtils.setField(req, "topicType", ChatTopicType.CUSTOM);
        ReflectionTestUtils.setField(req, "title", "new");
        return chatService.createSession(userUuid.toString(), req);
    }

    private com.ssafy.b205.backend.chat.adapter.web.dto.response.AppendMessageResponse append(String content) {
        AppendMessageRequest req = new AppendMessageRequest();
        ReflectionTestUtils.setField(req, "content", content);
        return chatService.appendUserMessage(userUuid.toString(), sessionUuid, req);
    }

    private java.time.Instant updatedAt() {
        return jdbc.queryForObject("select updated_at from chat_sessions where id = 1000", OffsetDateTime.class).toInstant();
    }

    private static MockResponse ok() {
        return new MockResponse().setHeader("Content-Type", "application/json").setBody("{\"ok\":true}");
    }

    private static void await(CountDownLatch latch) {
        try {
            latch.await(10, TimeUnit.SECONDS);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }
}
