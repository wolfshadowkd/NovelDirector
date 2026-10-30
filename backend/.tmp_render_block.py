async def _prepare_render(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    idempotency_key: str | None,
) -> dict[str, Any]:
    """Phase 1: validate the gate and reserve a `render_jobs` row.

    Returns either ``{"replay": <finished render>}`` or the render context
    (job row, beats, project, specs, state). Everything in the context is a
    plain dict, so it can be handed to a background task that owns a different
    session.
    """
    key = _key("render", idempotency_key) if idempotency_key else None

    async with transaction(session):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:pid))"), {"pid": project_id}
        )
        if key is not None:
            replay = await _replay_render_job(session, project_id, key)
            if replay:
                return {"replay": replay, "key": key}

        chapter = await _chapter(session, project_id, chapter_id)
        if chapter["status"] in {"finalized", "published"}:
            raise Conflict(
                "chapter is finalized; roll back before re-rendering",
                details={"chapter_id": chapter_id, "status": chapter["status"]},
            )
        if chapter["status"] == "invalidated":
            raise Conflict(
                "chapter was invalidated by rollback; commit a new Delta before rendering",
                details={"chapter_id": chapter_id},
            )
        await _render_gate(session, project_id, chapter_id)

        beats = await fetch_all(
            session,
            """
            SELECT b.*, s.location_name, s.goal_text, s.conflict, s.summary AS scene_summary
            FROM beats b JOIN scenes s ON s.id = b.scene_id
            WHERE b.project_id = :pid AND b.chapter_id = :cid
            ORDER BY s.seq, b.seq
            """,
            pid=project_id,
            cid=chapter_id,
        )
        if not beats:
            raise HardValidationFailed(
                "chapter has no Beats to render", details={"chapter_id": chapter_id}
            )

        project = await fetch_one(
            session,
            "SELECT p.id, p.state_version, p.current_branch, p.current_plan_version_id, "
            "       pp.chapter_word_min, pp.chapter_word_max "
            "FROM projects p LEFT JOIN platform_profiles pp ON pp.id = p.platform_id "
            "WHERE p.id = :pid",
            pid=project_id,
        )
        beat_length = length.beat_plan(
            project.get("chapter_word_min"),
            project.get("chapter_word_max"),
            chapter.get("length_preset"),
        )
        spec_rows = await fetch_all(
            session,
            "SELECT s.* FROM beat_render_specs s "
            "WHERE s.project_id = :pid AND s.chapter_id = :cid AND s.is_current",
            pid=project_id,
            cid=chapter_id,
        )
        specs_by_beat = {str(row["beat_id"]): row for row in spec_rows}
        state = await load_state(session, project_id)

        if key is None:
            # Deterministic fallback: same state version + same plan + same
            # current specs means the same logical render, so a client retry
            # (or a double click) must replay instead of rendering twice.
            fingerprint = ",".join(
                f"{row['beat_id']}:{row['spec_version']}"
                for row in sorted(spec_rows, key=lambda item: str(item["beat_id"]))
            )
            key = _deterministic_key(
                "render",
                project_id,
                chapter_id,
                int(project["state_version"]),
                project.get("current_plan_version_id"),
                fingerprint,
            )
            replay = await _replay_render_job(session, project_id, key)
            if replay:
                return {"replay": replay, "key": key}

        base_payload = json_dumps({"beats_total": len(beats), "beats_done": 0})
        job = await fetch_one(
            session,
            "SELECT * FROM render_jobs WHERE project_id = :pid AND idempotency_key = :key",
            pid=project_id,
            key=key,
        )
        if job and job["status"] == "succeeded":
            # The version row may have been deleted by a rollback even though
            # the job still says succeeded; fall through and render again.
            replay = await _replay_render_job(session, project_id, key)
            if replay:
                return {"replay": replay, "key": key}
        if job and job["status"] in {"queued", "running"}:
            # Never start a second render for the same logical request: it
            # would double the model spend and race the version counter.
            raise Conflict(
                "this render is already in progress",
                details={
                    "chapter_id": chapter_id,
                    "render_job_id": str(job["id"]),
                    "status": job["status"],
                },
            )
        if job:
            # A failed attempt reuses its row so the client's key still works
            # and the retry stays traceable as the same logical job.
            job = await fetch_one(
                session,
                """
                UPDATE render_jobs
                SET status = 'queued', attempt = attempt + 1,
                    payload = CAST(:payload AS JSONB), last_error = NULL,
                    locked_at = NULL, locked_by = NULL, finished_at = NULL,
                    updated_at = now()
                WHERE id = :jid
                RETURNING *
                """,
                jid=job["id"],
                payload=base_payload,
            )
        else:
            job = await fetch_one(
                session,
                """
                INSERT INTO render_jobs
                    (project_id, chapter_id, job_type, status, attempt,
                     idempotency_key, payload)
                VALUES (:pid, :cid, 'render_chapter', 'queued', 1, :key,
                        CAST(:payload AS JSONB))
                RETURNING *
                """,
                pid=project_id,
                cid=chapter_id,
                key=key,
                payload=base_payload,
            )

    return {
        "key": key,
        "job": job,
        "beats": beats,
        "project": project,
        "specs_by_beat": specs_by_beat,
        "state": state,
        "beat_length": beat_length,
    }


async def _execute_render(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str,
    ctx: dict[str, Any],
) -> dict[str, Any]:
    """Phase 2 + 3: generate Beat prose, then persist the chapter atomically."""
    job = ctx["job"]
    beats = ctx["beats"]
    project = ctx["project"]
    specs_by_beat = ctx["specs_by_beat"]
    state = ctx["state"]
    beat_length = ctx["beat_length"]
    job_id = str(job["id"])

    await session.execute(
        text(
            "UPDATE render_jobs SET status = 'running', updated_at = now() "
            "WHERE id = :jid AND status = 'queued'"
        ),
        {"jid": job_id},
    )
    await session.commit()

    rendered: list[str] = []
    beat_payloads: list[dict[str, Any]] = []
    beat_map: dict[str, Any] = {}
    beat_types: list[str] = []
    degraded_beats: list[str] = []
    try:
        for index, beat in enumerate(beats, start=1):
            spec = specs_by_beat.get(str(beat["id"]))
            spec_body = (spec or {}).get("spec") or {}
            prev_tail = rendered[-1].strip()[-300:] if rendered else ""
            fingerprints = _format_character_fingerprints(state, spec_body.get("actors"))
            word_guide = length.word_guide(beat_length)

            messages = [
                {
                    "role": "system",
                    "content": (
                        "你是商业网文共创系统的Narrator节点。\n"
                        "写作铁律：\n"
                        "1. 严格只呈现BeatRenderSpec中指定的facts_to_present，严禁把未安排或offstage的情节写出来；\n"
                        f"2. {word_guide}；\n"
                        "3. 保持设定的POV视角，严禁上帝视角说教；\n"
                        "4. 严格遵循各出场角色的语言指纹与性格，严禁千人一面或产生OOC；\n"
                        "5. 若提供了【上一拍结尾衔接】，必须顺承其语境、动作与情绪气口，保证段落行云流水。"
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"【场景环境】{beat.get('location_name', '当前场景')}\n"
                        f"【场景目标】{beat.get('goal_text', '')}\n"
                        f"【场景冲突】{beat.get('conflict', '')}\n"
                        f"【本Beat序号与类型】Beat #{beat.get('seq')}, {beat.get('beat_type')}\n"
                        f"【本Beat概要】{beat.get('delta_summary') or ''}\n"
                        + (f"【出场角色语言指纹】\n{fingerprints}\n" if fingerprints else "")
                        + (
                            f"【上一拍结尾衔接】\n...{prev_tail}\n"
                            "（请顺承上一拍语境与动作，自然衔接，严禁产生镜头断层）\n"
                            if prev_tail
                            else ""
                        )
                        + f"【渲染规格(BeatRenderSpec)】\n{json_dumps(spec_body)}\n"
                        f"请写出本Beat正文段落："
                    ),
                },
            ]

            res = await model_gateway.invoke(
                node="narrator",
                messages=messages,
                project_id=project_id,
                chapter_id=chapter_id,
                beat_id=str(beat["id"]),
                user_id=user_id,
                session=session,
                prompt_template="beat_render",
                prompt_version="v1",
                render_job_id=job_id,
                fallback_fn=lambda b=beat, s=spec_body: fake_llm.render_beat(
                    b, b, state, s, target_words=beat_length["beat_words"]
                ),
            )
            content = res.content
            if not content.strip():
                raise HardValidationFailed(
                    "model returned empty prose for a Beat; chapter was not written",
                    details={"beat_id": str(beat["id"]), "model": res.model},
                )

            rendered.append(content)
            beat_types.append(str(beat.get("beat_type")))
            if res.fallback:
                # Real model failed and the local fake wrote this beat. The text
                # is a placeholder, not authored prose: record it and block
                # finalize instead of shipping it silently.
                degraded_beats.append(str(beat["id"]))
            beat_map[str(beat["id"])] = {
                "seq": beat["seq"],
                "beat_type": beat["beat_type"],
                "spec_id": str(spec["id"]) if spec else None,
                "chars": len(content),
            }
            beat_payloads.append(
                {
                    "beat_id": str(beat["id"]),
                    "spec_id": spec.get("id") if spec else None,
                    "spec_version": spec.get("spec_version") if spec else None,
                    "content": content,
                    "model": res.model,
                }
            )
            # Persist progress so the UI can show "3/8 拍" during a render that
            # takes minutes, and flush the usage row the gateway wrote. Both go
            # out before the next (slow) model call, releasing the connection.
            await session.execute(
                text(
                    "UPDATE render_jobs SET payload = payload || CAST(:payload AS JSONB), "
                    "updated_at = now() WHERE id = :jid"
                ),
                {
                    "jid": job_id,
                    "payload": json_dumps({"beats_done": index}),
                },
            )
            await session.commit()
    except Exception:
        await session.rollback()
        await _mark_render_job_failed(session, project_id, job_id, "generation_failed")
        raise

    # ---- persist the result in one short transaction ----
    precheck = await fetch_one(
        session,
        "SELECT status FROM chapters WHERE project_id = :pid AND id = :cid",
        pid=project_id,
        cid=chapter_id,
    )
    if (precheck or {}).get("status") in {"finalized", "published", "invalidated"}:
        await _mark_render_job_failed(
            session, project_id, job_id, "chapter_became_immutable"
        )
        raise Conflict(
            "chapter became immutable while rendering; discard this render",
            details={"chapter_id": chapter_id, "status": (precheck or {}).get("status")},
        )

    async with transaction(session):
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:pid))"), {"pid": project_id}
        )
        locked_chapter = await _chapter(session, project_id, chapter_id)
        if locked_chapter["status"] in {"finalized", "published", "invalidated"}:
            raise Conflict(
                "chapter became immutable while rendering; discard this render",
                details={
                    "chapter_id": chapter_id,
                    "status": locked_chapter["status"],
                },
            )

        version_row = await fetch_one(
            session,
            "SELECT COALESCE(MAX(version), 0) AS v FROM chapter_versions WHERE chapter_id = :cid",
            cid=chapter_id,
        )
        next_version = int(version_row["v"]) + 1
        await session.execute(
            text(
                "UPDATE chapter_versions SET is_current = FALSE "
                "WHERE project_id = :pid AND chapter_id = :cid AND is_current"
            ),
            {"pid": project_id, "cid": chapter_id},
        )
        chapter_version = await fetch_one(
            session,
            """
            INSERT INTO chapter_versions
                (chapter_id, project_id, version, content, word_count, state_version,
                 beat_map, is_current, render_params, plan_version_id)
            VALUES
                (:cid, :pid, :version, '', 0, :state_version, '{}'::jsonb, TRUE,
                 CAST(:params AS JSONB), :plan)
            RETURNING *
            """,
            cid=chapter_id,
            pid=project_id,
            version=next_version,
            state_version=int(project["state_version"]),
            params=json_dumps(
                {
                    "mode": (
                        "fake"
                        if model_config_manager.get_config().provider == "fake"
                        else "model"
                    ),
                    "provider": model_config_manager.get_config().provider,
                    "beats": len(beats),
                }
            ),
            plan=project.get("current_plan_version_id"),
        )
        chapter_version_id = str(chapter_version["id"])

        await session.execute(
            text(
                "UPDATE beat_render_runs SET is_current = FALSE "
                "WHERE project_id = :pid AND chapter_id = :cid AND is_current"
            ),
            {"pid": project_id, "cid": chapter_id},
        )
        for payload in beat_payloads:
            await session.execute(
                text(
                    """
                    INSERT INTO beat_render_runs
                        (render_job_id, project_id, chapter_id, beat_id, spec_id,
                         spec_version, state_version, content, model, prompt_template,
                         prompt_version, is_current, chapter_version_id)
                    VALUES
                        (:job, :pid, :cid, :bid, :spec, :spec_version, :state_version,
                         :content, :model, 'beat_render', 'v1', TRUE, :version)
                    """
                ),
                {
                    "job": job_id,
                    "pid": project_id,
                    "cid": chapter_id,
                    "bid": payload["beat_id"],
                    "spec": payload["spec_id"],
                    "spec_version": payload["spec_version"],
                    "state_version": int(project["state_version"]),
                    "content": payload["content"],
                    "model": payload["model"],
                    "version": chapter_version_id,
                },
            )

        full_text = "\n\n".join(rendered)
        word_count = count_words(full_text)
        await session.execute(
            text(
                "UPDATE chapter_versions SET content = :content, word_count = :wc, "
                "beat_map = CAST(:map AS JSONB), "
                "render_params = render_params || CAST(:params AS JSONB) WHERE id = :vid"
            ),
            {
                "content": full_text,
                "wc": word_count,
                "map": json_dumps(beat_map),
                "params": json_dumps(
                    {"degraded": True, "degraded_beats": degraded_beats}
                    if degraded_beats
                    else {"degraded": False}
                ),
                "vid": chapter_version_id,
            },
        )

        await session.execute(
            text(
                """
                UPDATE chapters
                SET status = 'rendered',
                    state_version_before = COALESCE(state_version_before, :sv),
                    state_version_after = :sv,
                    word_count = :wc,
                    updated_at = now()
                WHERE project_id = :pid AND id = :cid
                """
            ),
            {
                "sv": int(project["state_version"]),
                "wc": word_count,
                "pid": project_id,
                "cid": chapter_id,
            },
        )
        # Keep the shelf's word count / last-edited stamp honest.
        await touch_project(session, project_id)
        await session.execute(
            text("DELETE FROM chapter_chunks WHERE project_id = :pid AND chapter_id = :cid"),
            {"pid": project_id, "cid": chapter_id},
        )
        await session.execute(
            text(
                """
                INSERT INTO chapter_chunks
                    (project_id, chapter_id, chunk_seq, content, facts)
                VALUES (:pid, :cid, 1, :content, CAST(:facts AS JSONB))
                """
            ),
            {
                "pid": project_id,
                "cid": chapter_id,
                "content": full_text,
                "facts": json_dumps([{"beat_id": k, **v} for k, v in beat_map.items()]),
            },
        )
        job = await fetch_one(
            session,
            """
            UPDATE render_jobs
            SET status = 'succeeded', finished_at = now(), updated_at = now(),
                payload = CAST(:payload AS JSONB)
            WHERE id = :jid
            RETURNING *
            """,
            payload=json_dumps(
                {
                    "chapter_version_id": chapter_version_id,
                    "word_count": word_count,
                    "beat_types": beat_types,
                    "degraded": bool(degraded_beats),
                    "degraded_beats": degraded_beats,
                    "beats_total": len(beats),
                    "beats_done": len(beats),
                }
            ),
            jid=job_id,
        )
        chapter_version = await fetch_one(
            session,
            "SELECT * FROM chapter_versions WHERE id = :vid",
            vid=chapter_version_id,
        )

    return {
        "chapter_version": chapter_version,
        "render_job": job,
        "replay": False,
        "degraded": bool(degraded_beats),
        "degraded_beats": degraded_beats,
    }


async def render_chapter(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Render a chapter without holding a transaction across model calls.

    A chapter is 5-12 minutes of model time. The old implementation kept a pool
    connection, a write transaction and `pg_advisory_xact_lock` for that whole
    window, so a handful of concurrent renders exhausted the pool and blocked
    every write on the project. The flow is now three phases:

    1. short transaction: validate, reserve a `render_jobs` row;
    2. no transaction: generate Beat prose (progress is committed per Beat);
    3. short transaction: write the new version and runs atomically.

    `POST /render?background=true` runs the same two later phases in a task with
    its own session, because an HTTP request is the wrong owner for a 10-minute
    job: the connection dies with the tab, and nothing is pollable.
    """
    ctx = await _prepare_render(session, project_id, chapter_id, idempotency_key)
    if "replay" in ctx:
        return ctx["replay"]
    return await _execute_render(session, project_id, chapter_id, user_id, ctx)


# Strong references to in-flight background renders. asyncio only keeps weak
# references to tasks, so without this a GC pass can drop a running render.
_BACKGROUND_RENDERS: set[asyncio.Task[Any]] = set()


async def _run_background_render(
    project_id: str,
    chapter_id: str,
    user_id: str,
    ctx: dict[str, Any],
) -> None:
    from app.db.session import SessionLocal

    try:
        async with SessionLocal() as background_session:
            await _execute_render(
                background_session, project_id, chapter_id, user_id, ctx
            )
    except Exception:  # noqa: BLE001 - the job row already carries the failure
        logger.exception(
            "background render failed project=%s chapter=%s job=%s",
            project_id,
            chapter_id,
            ctx["job"]["id"],
        )


async def start_render_background(
    session: AsyncSession,
    project_id: str,
    chapter_id: str,
    user_id: str,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Queue a chapter render and return immediately with a pollable job."""
    ctx = await _prepare_render(session, project_id, chapter_id, idempotency_key)
    if "replay" in ctx:
        return {**ctx["replay"], "queued": False, "idempotency_key": ctx["key"]}

    job = ctx["job"]
    task = asyncio.create_task(
        _run_background_render(project_id, chapter_id, user_id, ctx)
    )
    _BACKGROUND_RENDERS.add(task)
    task.add_done_callback(_BACKGROUND_RENDERS.discard)
    return {
        "queued": True,
        "render_job_id": str(job["id"]),
        "idempotency_key": ctx["key"],
        "status": job["status"],
        "beats_total": len(ctx["beats"]),
        "beats_done": 0,
    }


async def render_job_status(
    session: AsyncSession, project_id: str, chapter_id: str, job_id: str
) -> dict[str, Any]:
    """Poll one render job: status, per-Beat progress, failure reason."""
    job = await fetch_one(
        session,
        "SELECT * FROM render_jobs WHERE project_id = :pid AND chapter_id = :cid "
        "AND id = :jid",
        pid=project_id,
        cid=chapter_id,
        jid=job_id,
    )
    if not job:
        raise NotFound("render job not found", details={"render_job_id": job_id})
    payload = job.get("payload") or {}
    total = int(payload.get("beats_total") or 0)
    done = int(payload.get("beats_done") or 0)
    return {
        "render_job_id": str(job["id"]),
        "status": job["status"],
        "attempt": int(job.get("attempt") or 0),
        "beats_total": total,
        "beats_done": done,
        "progress": (done / total) if total else (1.0 if job["status"] == "succeeded" else 0.0),
        "chapter_version_id": payload.get("chapter_version_id"),
        "word_count": payload.get("word_count"),
        "degraded": bool(payload.get("degraded")),
        "degraded_beats": payload.get("degraded_beats") or [],
        "error": payload.get("error") or job.get("last_error"),
        "created_at": str(job.get("created_at")),
        "finished_at": str(job.get("finished_at")) if job.get("finished_at") else None,
    }
