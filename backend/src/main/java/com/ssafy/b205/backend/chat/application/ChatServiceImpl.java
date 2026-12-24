package com.ssafy.b205.backend.chat.application;

import com.ssafy.b205.backend.chat.adapter.web.dto.request.AppendMessageRequest;
import com.ssafy.b205.backend.chat.adapter.web.dto.request.CreateSessionRequest;
import com.ssafy.b205.backend.chat.adapter.web.dto.response.AppendMessageResponse;
import com.ssafy.b205.backend.chat.adapter.web.dto.response.ChatSessionSummaryResponse;
import com.ssafy.b205.backend.chat.adapter.web.dto.response.CreateSessionResponse;
import com.ssafy.b205.backend.chat.adapter.web.dto.response.HistoryResponse;
import com.ssafy.b205.backend.chat.domain.entity.ChatSession;
import com.ssafy.b205.backend.chat.domain.entity.ChatSessionPersona;
import com.ssafy.b205.backend.chat.domain.repository.ChatSessionPersonaRepository;
import com.ssafy.b205.backend.chat.domain.repository.ChatSessionRepository;
import com.ssafy.b205.backend.persona.domain.entity.Persona;
import com.ssafy.b205.backend.persona.domain.repository.PersonaRepository;
import com.ssafy.b205.backend.user.domain.entity.User;
import com.ssafy.b205.backend.user.domain.repository.UserRepository;
import com.ssafy.b205.backend.infra.client.fastai.FastAiGateway;
import com.ssafy.b205.backend.infra.client.fastai.FastAiProperties;
import com.ssafy.b205.backend.infra.mongo.chat.ChatMessageDoc;
import com.ssafy.b205.backend.infra.mongo.chat.ChatMessageRepository;
import com.ssafy.b205.backend.infra.sse.SseEmitterRegistry;
import com.ssafy.b205.backend.support.error.AppException;
import com.ssafy.b205.backend.support.error.ErrorCode;
import com.ssafy.b205.backend.support.response.PageResponse;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.data.domain.PageRequest;
import org.springframework.data.domain.Sort;
import org.springframework.http.codec.ServerSentEvent;
import org.springframework.stereotype.Service;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionTemplate;
import org.springframework.web.reactive.function.client.WebClientResponseException;
import org.springframework.web.servlet.mvc.method.annotation.SseEmitter;
import org.bson.types.ObjectId;
import reactor.core.Disposable;
import reactor.core.publisher.Flux;
import reactor.core.publisher.Mono;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.time.Duration;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.Executor;
import java.util.concurrent.Executors;

@Slf4j
@Service
@RequiredArgsConstructor
public class ChatServiceImpl implements ChatService {
    private static final Executor asyncExecutor = Executors.newFixedThreadPool(5);
    private static final ObjectMapper objectMapper = new ObjectMapper();

    private static final String E_OWNER = "[ChatSvc-E01] 세션 소유자 불일치";
    private static final String E_NOTF  = "[ChatSvc-E02] 세션을 찾을 수 없습니다.";
    private static final String T_FAIL  = "[ChatSvc-E05] 중단 실패(전달오류)";

    private final ChatSessionRepository sessionRepo;
    private final ChatSessionPersonaRepository cspRepo;
    private final ChatMessageRepository msgRepo; // Mongo
    private final PersonaRepository personaRepo;
    private final UserRepository userRepository;
    private final FastAiGateway gateway;
    private final SseEmitterRegistry emitterRegistry;
    private final PlatformTransactionManager transactionManager;
    private final FastAiProperties fastAiProps;

    /** UUID → 내부 int id */
    private int toUserId(String userUuid) {
        final User u = userRepository.findByUuidAndDeletedAtIsNull(UUID.fromString(userUuid))
                .orElseThrow(() -> new AppException(ErrorCode.NOT_FOUND, "사용자를 찾을 수 없습니다."));
        return u.getId();
    }

    // ============ Session ============

    /**
     * AI 서비스 호출은 트랜잭션 밖에서 한다. DB 커넥션을 쥔 채 외부 응답을 기다리지 않기 위함이다.
     * 세션 UUID를 먼저 정해 AI 세션을 만들고, 성공했을 때만 DB에 저장한다.
     * 이 순서의 절충: AI 호출이 실패하면 DB에 남는 것이 없는 대신, DB 저장이 실패하면 주인 없는 AI 세션이 남는다.
     * 그래서 저장에 실패하면 AI에 STOP을 보내 토론이 이어지지 않게 한다(최선 노력이며 AI 세션을 지우지는 않는다).
     */
    @Override
    public CreateSessionResponse createSession(String userUuid, CreateSessionRequest req) {
        final EnabledPersonas enabled = readTx().execute(status -> {
            final int userId = toUserId(userUuid);
            return new EnabledPersonas(userId, personaRepo.findEnabledByUserId(userId));
        });
        final List<String> personaCodes = enabled.personas().stream().map(Persona::getCode).toList();
        final UUID sessionUuid = UUID.randomUUID();

        // AI 서비스 세션도 미리 생성 (빈 메시지로 초기화)
        // 세션이 생성되지 않은 상태에서 스트림 연결을 방지하기 위함
        try {
            log.info("[ChatSvc-01] AI 서비스 세션 미리 생성 sessionUuid={}, personas={}", sessionUuid, personaCodes);
            // 빈 메시지로 AI 서비스 세션 생성 (실제 메시지는 나중에 전송)
            gateway.start(sessionUuid.toString(), "", 3000, personaCodes);
            log.info("[ChatSvc-02] AI 서비스 세션 생성 완료 sessionUuid={}", sessionUuid);
        } catch (Exception e) {
            log.error("[ChatSvc-E11] AI 서비스 세션 생성 실패 sessionUuid={}, error={}", sessionUuid, e.getMessage());
            throw new AppException(ErrorCode.INTERNAL_ERROR, "AI 서비스 세션 생성 실패: " + e.getMessage());
        }

        final ChatSession session;
        try {
            session = writeTx().execute(status -> {
                final ChatSession saved = sessionRepo.save(ChatSession.createWithUuid(
                        enabled.userId(), sessionUuid, req.getTopicType(), req.getTitle(), req.getTicker(), req.getCompanyNewsId()));
                // 세션-페르소나 스냅샷
                cspRepo.saveAll(enabled.personas().stream()
                        .map(p -> ChatSessionPersona.of(saved.getId(), p.getId()))
                        .toList());
                return saved;
            });
        } catch (RuntimeException e) {
            log.error("[ChatSvc-E15] 세션 저장 실패, AI 세션 중단 요청 sessionUuid={}", sessionUuid, e);
            stopOrphanAiSession(sessionUuid);
            throw e;
        }

        return new CreateSessionResponse(
                session.getUuid(),
                personaCodes,
                session.getCreatedAt().toInstant() // ✅ DTO가 Instant
        );
    }

    /** DB에 저장되지 못한 AI 세션을 멈춘다. 실패해도 로그만 남겨 원래 예외를 가리지 않는다. */
    private void stopOrphanAiSession(UUID sessionUuid) {
        try {
            gateway.control(sessionUuid.toString(), "STOP", null);
        } catch (RuntimeException e) {
            log.warn("[ChatSvc-W15] 저장되지 못한 AI 세션 중단 실패 sessionUuid={}", sessionUuid, e);
        }
    }

    @Override
    @Transactional(readOnly = true)
    public PageResponse<ChatSessionSummaryResponse> listSessions(String userUuid, int page, int size) {
        final int userId = toUserId(userUuid);
        final int safePage = Math.max(0, page);
        final int safeSize = Math.max(1, Math.min(100, size));
        final var pageable = PageRequest.of(safePage, safeSize, Sort.by(Sort.Direction.DESC, "updatedAt"));
        return PageResponse.of(
                sessionRepo.findByUserIdAndDeletedAtIsNull(userId, pageable)
                        .map(ChatSessionSummaryResponse::from)
        );
    }

    @Override
    @Transactional
    public void deleteSession(String userUuid, UUID sessionUuid) {
        final int userId = toUserId(userUuid);
        final ChatSession session = loadOwnedSession(userId, sessionUuid);
        session.markDeleted();
    }

    /** 소유권 확인, AI 호출, updated_at 갱신을 나눠 AI 응답을 기다리는 동안 DB 커넥션을 쥐지 않는다. */
    @Override
    public AppendMessageResponse appendUserMessage(String userUuid, UUID sessionUuid, AppendMessageRequest req) {
        // 채팅방 입장 시 이미 세션이 존재하므로, 세션 검증만 수행
        final int sessionDbId = requireOwnedSession(userUuid, sessionUuid);
        final String content = req.getContent();

        final ChatMessageDoc saved = msgRepo.save(ChatMessageDoc.builder()
                .sessionUuid(sessionUuid)
                .role("user")
                .content(content)
                .ts(Instant.now())
                .build());

        final long userMsgCount = msgRepo.countBySessionUuidAndRole(sessionUuid, "user");

        if (userMsgCount <= 1) {
            startAiSession(sessionDbId, sessionUuid, content);
        } else {
            sendInputOrRecreateSession(sessionDbId, sessionUuid, content);
        }

        writeTx().executeWithoutResult(status -> sessionRepo.touchUpdatedAt(sessionDbId, OffsetDateTime.now()));
        return new AppendMessageResponse(saved.getId());
    }

    /** 세션의 페르소나로 AI 세션을 시작하면서 메시지를 전달한다(동기). */
    private void startAiSession(int sessionDbId, UUID sessionUuid, String content) {
        final List<String> personas = readTx().execute(status -> {
            final var personaIds = cspRepo.findPersonaIdsBySessionId(sessionDbId);
            if (personaIds.isEmpty()) {
                throw new AppException(ErrorCode.BAD_REQUEST, "세션의 페르소나 매핑이 없습니다.");
            }
            return personaRepo.findAllById(personaIds).stream().map(Persona::getCode).toList();
        });
        try {
            log.info("[ChatSvc-11] AI 세션 시작 (동기) sessionUuid={}, personas={}", sessionUuid, personas);
            gateway.start(sessionUuid.toString(), content, 3000, personas);
            log.info("[ChatSvc-12] AI 세션 시작 완료 sessionUuid={}", sessionUuid);
        } catch (Exception e) {
            log.error("[ChatSvc-E12] AI 세션 시작 실패 sessionUuid={}, error={}", sessionUuid, e.getMessage());
            throw new AppException(ErrorCode.INTERNAL_ERROR, "AI 서비스 세션 시작 실패: " + e.getMessage());
        }
    }

    /**
     * 사용자 입력을 전달한다(동기). AI 세션은 AI 서비스 메모리에만 있어 재시작하면 사라지고 /input이 404를 준다.
     * 이때만 /start로 한 번 다시 만든다. 새 AI 세션에는 이전 대화가 없다.
     */
    private void sendInputOrRecreateSession(int sessionDbId, UUID sessionUuid, String content) {
        try {
            log.info("[ChatSvc-13] 사용자 입력 전달 (동기) sessionUuid={}", sessionUuid);
            gateway.sendUserInput(sessionUuid.toString(), content);
            log.info("[ChatSvc-14] 사용자 입력 전달 완료 sessionUuid={}", sessionUuid);
        } catch (WebClientResponseException.NotFound e) {
            log.warn("[ChatSvc-W13] AI 세션이 없어 다시 시작 sessionUuid={}", sessionUuid);
            startAiSession(sessionDbId, sessionUuid, content);
        } catch (Exception e) {
            log.error("[ChatSvc-E13] 사용자 입력 전달 실패 sessionUuid={}, error={}", sessionUuid, e.getMessage());
            throw new AppException(ErrorCode.INTERNAL_ERROR, "AI 서비스 입력 전달 실패: " + e.getMessage());
        }
    }

    // ============ Stream ============

    @Override
    @Transactional(readOnly = true)
    public SseEmitter streamAssistant(String userUuid, UUID sessionUuid, String deviceId, String lastEventId) {
        final int userId = toUserId(userUuid);
        // 채팅방 입장 시 이미 세션이 존재하므로, 세션 검증만 수행
        final ChatSession session = loadOwnedSession(userId, sessionUuid); // 소유권 검증
        final int sessionDbId = session.getId();

        final SseEmitter emitter = emitterRegistry.create(sessionUuid, deviceId, lastEventId);
        replayMissedMessages(emitter, sessionUuid, lastEventId);
        final Disposable keepAlive = startKeepAlive(emitter);

        // ready 이벤트가 늦으면 경고만 남긴다. 스레드를 붙잡고 기다리지 않도록 타이머로 처리한다.
        final int readyWarnAfterMs = fastAiProps.getReadyWarnAfterMs();
        final Disposable readyWatch = Mono.delay(Duration.ofMillis(readyWarnAfterMs))
                .subscribe(tick -> log.warn("[ChatSvc-W31] AI 서비스 ready 이벤트를 {}ms 내에 받지 못함 (스트림은 계속 유지) sessionUuid={}",
                        readyWarnAfterMs, sessionUuid));

        final Disposable sub = gateway.stream(sessionUuid.toString())
                .doOnError(err -> {
                    // AI 서비스 스트림 에러는 프론트엔드 스트림을 종료하지 않음
                    log.warn("[ChatSvc-W21] AI 서비스 스트림 에러 (프론트엔드 스트림은 유지) msg={}", err.getMessage());
                    // emitter.completeWithError(err); // 주석 처리
                })
                .doOnComplete(() -> {
                    // AI 서비스 스트림이 완료되어도 프론트엔드 스트림은 유지
                    log.debug("[ChatSvc-22] AI 서비스 스트림 완료 (프론트엔드 스트림은 유지)");
                    // emitter.complete(); // 주석 처리
                })
                .subscribe((ServerSentEvent<String> sse) -> {
                    try {
                        final String eventName = (sse.event() != null ? sse.event() : "message");
                        final String data = sse.data();
                        final String eventId = sse.id();
                        log.debug("[ChatSvc-23] AI 서비스 이벤트 수신 event={}, id={}, data={}", eventName, eventId, data);
                        final String defaultPayload = buildPayload(eventName, eventId, data, null, null);

                        // ready 이벤트 처리: AI 서비스가 세션과 스트림 준비 완료를 알릴 때
                        if ("ready".equals(eventName)) {
                            log.info("[ChatSvc-24] AI 서비스 ready 이벤트 수신 (세션 및 스트림 준비 완료)");
                            readyWatch.dispose();
                            emitter.send(buildEvent(eventName, eventId, defaultPayload));
                            return;
                        }

                        // close 이벤트 처리: AI 서비스가 스트림 종료를 알릴 때
                        // 하지만 채팅은 계속 유지되어야 하므로 close 이벤트를 무시
                        if ("close".equals(eventName)) {
                            log.debug("[ChatSvc-25] AI 서비스 close 이벤트 수신 (무시하고 계속 유지)");
                            return; // 스트림 종료하지 않고 계속 유지
                        }

                        // error 이벤트 처리: AI 서비스가 에러를 알릴 때
                        if ("error".equals(eventName)) {
                            log.debug("[ChatSvc-26] AI 서비스 error 이벤트 수신 (무시하고 계속 유지) data={}", data);
                            return; // 스트림 종료하지 않고 계속 유지
                        }

                        // FastAPI가 빈 message 이벤트를 heartbeat 용도로 보내는 경우는 프론트로 전달하지 않음
                        if ("message".equals(eventName) && (data == null || data.isBlank())) {
                            log.trace("[ChatSvc-27] 빈 message 이벤트 무시");
                            return;
                        }

                        // 메시지 이벤트는 Mongo에 저장 (token chunk가 아니라 완성 텍스트 기준이면 게이트웨이 쪽에서 제어)
                        if ("message".equals(eventName)) {
                            final AiPayload aiPayload = parseAiPayload(data);
                            final String finalContent = (aiPayload != null && aiPayload.getContent() != null)
                                    ? aiPayload.getContent()
                                    : data;
                            final Long seq = parseSeq(eventId);
                            final UUID finalSessionUuid = sessionUuid;
                            final int finalSessionDbId = sessionDbId;
                            final String upstreamEventId = eventId;
                            final String emitterEventId = new ObjectId().toHexString();
                            final ChatMessageDoc doc = ChatMessageDoc.builder()
                                    .id(emitterEventId)
                                    .sessionUuid(finalSessionUuid)
                                    .role("assistant")
                                    .content(finalContent)
                                    .speaker(aiPayload != null ? aiPayload.getSpeaker() : null)
                                    .turn(aiPayload != null ? aiPayload.getTurn() : null)
                                    .aiTsMs(aiPayload != null ? aiPayload.getTsMs() : null)
                                    .rawPayload(data)
                                    .ts(Instant.now())
                                    .seq(seq)
                                    .build();

                            final String payload = buildPayload(eventName, emitterEventId, data, aiPayload, upstreamEventId);
                            emitter.send(buildEvent(eventName, emitterEventId, payload));

                            // MongoDB 저장은 비동기로 처리 (프론트엔드 전달을 블로킹하지 않음)
                            CompletableFuture.runAsync(() -> {
                                try {
                                    msgRepo.save(doc);
                                    new TransactionTemplate(transactionManager).executeWithoutResult(status ->
                                            sessionRepo.touchUpdatedAt(finalSessionDbId, OffsetDateTime.now())
                                    );
                                    log.debug("[ChatSvc-28] 메시지 저장 완료 docId={}", doc.getId());
                                } catch (Exception e) {
                                    log.warn("[ChatSvc-W28] 메시지 저장 실패 msg={}", e.getMessage());
                                }
                            }, asyncExecutor);
                            
                            return;
                        }

                        emitter.send(buildEvent(eventName, eventId, defaultPayload));
                    } catch (Exception e) {
                        log.error("[ChatSvc-E29] SSE send error (연결 종료) msg={}", e.getMessage(), e);
                        emitter.completeWithError(e);
                        throw new RuntimeException("SSE 전송 실패로 연결 종료", e);
                    }
                });

        Runnable disposeAll = () -> {
            sub.dispose();
            keepAlive.dispose();
            readyWatch.dispose();
        };
        emitter.onCompletion(disposeAll);
        emitter.onTimeout(disposeAll);
        emitter.onError(e -> disposeAll.run());

        return emitter;
    }

    @Override
    public void interrupt(String userUuid, UUID sessionUuid) {
        requireOwnedSession(userUuid, sessionUuid);
        try {
            gateway.control(sessionUuid.toString(), "STOP", null); // FastAPI는 STOP 액션 사용
        } catch (Exception e) {
            throw new AppException(ErrorCode.BAD_REQUEST, T_FAIL);
        }
    }

    @Override
    @Transactional(readOnly = true)
    public HistoryResponse history(String userUuid, UUID sessionUuid, int limit) {
        final int userId = toUserId(userUuid);
        loadOwnedSession(userId, sessionUuid);

        final var page = msgRepo.findBySessionUuidOrderByTsDesc(
                sessionUuid, PageRequest.of(0, Math.max(1, limit))
        );

        // 최신→과거로 온 리스트를 복사 후 역순(과거→최신)으로 전달
        final var docs = new ArrayList<>(page.getContent());
        Collections.reverse(docs);
        return HistoryResponse.from(docs);
    }

    @Override
    @Transactional(readOnly = true)
    public com.ssafy.b205.backend.chat.adapter.web.dto.response.HistoryCursorResponse
    history2(String userUuid, UUID sessionUuid, int limit, String cursorId) {
        final int userId = toUserId(userUuid);
        loadOwnedSession(userId, sessionUuid);

        final int limitClamped = Math.max(1, Math.min(100, limit));
        final var pageable = PageRequest.of(0, limitClamped + 1); // limit+1 조회

        ObjectId cursorObjectId = null;
        if (cursorId != null && !cursorId.isBlank()) {
            try {
                cursorObjectId = new ObjectId(cursorId);
            } catch (IllegalArgumentException e) {
                throw new AppException(ErrorCode.BAD_REQUEST, "유효하지 않은 cursor 입니다.");
            }
        }

        final List<ChatMessageDoc> docsDesc = (cursorObjectId == null)
                ? msgRepo.pageFirst(sessionUuid, pageable)
                : msgRepo.pageByCursor(sessionUuid, cursorObjectId, pageable);

        final boolean hasMore = docsDesc.size() > limitClamped;
        final List<ChatMessageDoc> sliceDesc = hasMore ? docsDesc.subList(0, limitClamped) : docsDesc;
        final String nextCursor = (hasMore && !sliceDesc.isEmpty())
                ? sliceDesc.get(sliceDesc.size() - 1).getId()
                : null;

        // _id desc → 응답은 과거→최신
        final var orderedAsc = new ArrayList<>(sliceDesc);
        Collections.reverse(orderedAsc);

        return com.ssafy.b205.backend.chat.adapter.web.dto.response.HistoryCursorResponse.of(
                orderedAsc,
                nextCursor,
                hasMore
        );
    }


    @Override
    public void resume(String userUuid, UUID sessionUuid) {
        requireOwnedSession(userUuid, sessionUuid);
        gateway.control(sessionUuid.toString(), "RESUME", null);
    }

    @Override
    public void changePace(String userUuid, UUID sessionUuid, int paceMs) {
        requireOwnedSession(userUuid, sessionUuid);
        gateway.control(sessionUuid.toString(), "CHANGE_PACE", paceMs);
    }

    private String buildPayload(String eventName, String eventId, String rawData, AiPayload parsed, String upstreamEventId) {
        try {
            final ObjectNode node = objectMapper.createObjectNode();
            node.put("event", eventName);
            if (eventId != null) {
                node.put("eventId", eventId);
            }
            if (rawData != null) {
                node.put("raw", rawData);
            }
            if (parsed != null) {
                if (parsed.getContent() != null) {
                    node.put("content", parsed.getContent());
                }
                if (parsed.getSpeaker() != null) {
                    node.put("speaker", parsed.getSpeaker());
                }
                if (parsed.getTurn() != null) {
                    node.put("turn", parsed.getTurn());
                }
                if (parsed.getTsMs() != null) {
                    node.put("tsMs", parsed.getTsMs());
                }
                if (parsed.getSessionId() != null) {
                    node.put("sessionId", parsed.getSessionId());
                }
            }
            if (upstreamEventId != null) {
                node.put("aiEventId", upstreamEventId);
            }
            return objectMapper.writeValueAsString(node);
        } catch (Exception e) {
            log.debug("[ChatSvc-41] payload 직렬화 실패 msg={}", e.getMessage());
            return rawData != null ? rawData : "";
        }
    }

    private SseEmitter.SseEventBuilder buildEvent(String eventName, String eventId, String payload) {
        SseEmitter.SseEventBuilder builder = SseEmitter.event()
                .name(eventName)
                .data(payload);
        if (eventId != null) {
            builder = builder.id(eventId);
        }
        return builder;
    }

    private AiPayload parseAiPayload(String data) {
        if (data == null || data.isBlank()) {
            return null;
        }
        try {
            JsonNode node = objectMapper.readTree(data);
            final JsonNode contentNode = node.get("content");
            final JsonNode speakerNode = node.get("speaker");
            final JsonNode sessionNode = node.get("session_id");
            final JsonNode turnNode = node.get("turn");
            final JsonNode tsNode = node.get("ts_ms");
            final String content = contentNode != null && contentNode.isTextual() ? contentNode.asText() : null;
            final String speaker = speakerNode != null && speakerNode.isTextual() ? speakerNode.asText() : null;
            final String sessionId = sessionNode != null && sessionNode.isTextual() ? sessionNode.asText() : null;
            final Integer turn = turnNode != null && turnNode.isNumber() ? turnNode.intValue() : null;
            final Long tsMs = tsNode != null && tsNode.isNumber() ? tsNode.longValue() : null;
            if (content == null && speaker == null && turn == null && tsMs == null && sessionId == null) {
                return null; // 빈 json일 때는 굳이 객체 생성하지 않음
            }
            return new AiPayload(content, speaker, turn, tsMs, sessionId);
        } catch (Exception e) {
            log.debug("[ChatSvc-42] AI payload 파싱 실패 msg={}", e.getMessage());
            return null;
        }
    }

    private void replayMissedMessages(SseEmitter emitter, UUID sessionUuid, String lastEventId) {
        if (lastEventId == null || lastEventId.isBlank()) {
            return;
        }
        try {
            final ObjectId cursor = new ObjectId(lastEventId);
            final List<ChatMessageDoc> docs = msgRepo.findAfterId(sessionUuid, cursor);
            for (ChatMessageDoc doc : docs) {
                try {
                    emitter.send(SseEmitter.event()
                            .id(doc.getId())
                            .name("message")
                            .data(doc.getContent()));
                } catch (Exception sendError) {
                    log.debug("[ChatSvc-43] replay send interrupted msg={}", sendError.getMessage());
                    return;
                }
            }
        } catch (IllegalArgumentException e) {
            log.warn("[ChatSvc-W44] lastEventId {} is not a valid ObjectId", lastEventId);
        } catch (Exception e) {
            log.warn("[ChatSvc-W45] replay send error msg={}", e.getMessage());
        }
    }

    private Disposable startKeepAlive(SseEmitter emitter) {
        return Flux.interval(Duration.ofSeconds(15))
                .subscribe(tick -> {
                    try {
                        emitter.send(SseEmitter.event()
                                .name("ping")
                                .data("keep-alive"));
                    } catch (Exception e) {
                        log.warn("[ChatSvc-W46] keep-alive send failed, completing emitter msg={}", e.getMessage());
                        emitter.completeWithError(e);
                    }
                });
    }

    private Long parseSeq(String eventId) {
        if (eventId == null || eventId.isBlank()) {
            return null;
        }
        try {
            return Long.parseLong(eventId);
        } catch (NumberFormatException e) {
            return null;
        }
    }

    private ChatSession loadOwnedSession(Integer userId, UUID sessionUuid) {
        final ChatSession s = sessionRepo.findByUuidAndDeletedAtIsNull(sessionUuid)
                .orElseThrow(() -> new AppException(ErrorCode.NOT_FOUND, E_NOTF));
        if (!s.getUserId().equals(userId)) {
            throw new AppException(ErrorCode.FORBIDDEN, E_OWNER);
        }
        return s;
    }

    /** 짧은 읽기 트랜잭션으로 소유권을 확인하고 세션의 내부 id를 돌려준다. 돌아오면 커넥션은 반납된 상태다. */
    private int requireOwnedSession(String userUuid, UUID sessionUuid) {
        return readTx().execute(status -> loadOwnedSession(toUserId(userUuid), sessionUuid).getId());
    }

    private TransactionTemplate readTx() {
        final TransactionTemplate tx = new TransactionTemplate(transactionManager);
        tx.setReadOnly(true);
        return tx;
    }

    private TransactionTemplate writeTx() {
        return new TransactionTemplate(transactionManager);
    }

    private record EnabledPersonas(int userId, List<Persona> personas) {
    }

    private static class AiPayload {
        private final String content;
        private final String speaker;
        private final Integer turn;
        private final Long tsMs;
        private final String sessionId;

        private AiPayload(String content, String speaker, Integer turn, Long tsMs, String sessionId) {
            this.content = content;
            this.speaker = speaker;
            this.turn = turn;
            this.tsMs = tsMs;
            this.sessionId = sessionId;
        }

        public String getContent() {
            return content;
        }

        public String getSpeaker() {
            return speaker;
        }

        public Integer getTurn() {
            return turn;
        }

        public Long getTsMs() {
            return tsMs;
        }

        public String getSessionId() {
            return sessionId;
        }
    }
}
