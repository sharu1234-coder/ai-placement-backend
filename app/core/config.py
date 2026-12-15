import ipaddress
import os
from typing import Optional
from urllib.parse import urlparse

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "AI Placement OS Backend"
    environment: str = "development"
    debug: bool = True

    database_url: str = "sqlite:///./app.db"

    # Dev-only default. Must be overridden via JWT_SECRET_KEY in .env before any real deployment.
    jwt_secret_key: str = "dev-only-insecure-secret-change-in-production"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 7

    ai_provider: str = "ollama"

    # Load the local speech-to-text model at startup instead of on the first spoken answer.
    #
    # Measured on 2026-10-18: the faster-whisper model takes 2.09s to load and 0.000s once
    # cached, and that 2.09s was being paid by whichever student happened to submit the first
    # voice answer after a restart. Moving it to startup does not make the model faster; it
    # moves a one-off cost off a student's critical path and onto the server's own boot.
    #
    # Only affects the local `ollama` provider, which is the only one that loads speech models
    # in-process. Default on, because the cost of being wrong is a background thread that
    # loads a model slightly earlier than it otherwise would; set false on a machine where
    # memory at boot matters more than the first answer's latency.
    warm_speech_models_on_startup: bool = True

    # Which voice the local text-to-speech driver should speak with: "female", "male", or
    # "system" to keep whatever the host's default is.
    #
    # Default "female" because the product's voice companion is specified as a warm female
    # career coach, and nothing previously asked the driver for a voice at all -- so it used
    # the host default, which on the development machine is "Microsoft David Desktop", a male
    # voice measured at a median fundamental near 110 Hz. The female voice was already
    # installed; it was simply never selected.
    #
    # This is a *preference*, not a guarantee: a host with no matching voice keeps its default
    # rather than failing synthesis. Expressed as a gender rather than a voice name so the
    # setting still means something on a Linux host running espeak-ng, whose voice ids are
    # entirely different. See `select_voice` in app/speech/voice_selection.py -- which is now
    # the single implementation. It used to live in app/ai/ollama_provider.py only, which is
    # why this setting had no effect on the Voice Career Coach: that path runs through
    # app/speech/pyttsx3_tts.py, which never selected a voice at all.
    tts_voice_gender: str = "female"

    # Whether an unsatisfiable `tts_voice_gender` is an error or a downgrade.
    #
    # False keeps the established behaviour: a host with no matching voice speaks with its
    # default, because a student would rather hear the wrong voice than silence. The fallback
    # is now logged as a warning and reported by `/api/v1/diagnostics/voice` either way -- it
    # is the silence about it, not the fallback itself, that hid this defect.
    #
    # Set True on a deployment where speaking in the wrong voice is worse than failing the
    # turn; synthesis then raises a typed `SpeechUnavailable` naming the real cause.
    tts_voice_required: bool = False

    # Speaking rate passed to the driver, or 0 to keep its default.
    #
    # 0, because the default was measured and is already fine. On this host with Zira, the
    # driver default (SAPI rate 200) renders the 12-word technical test line at **167 wpm**;
    # forcing rate 175 gives **149 wpm**. Conversational English is about 150-180 wpm, so the
    # default already sits inside that band and overriding it would be an aesthetic
    # preference dressed up as a fix -- and one nobody here can verify without listening.
    #
    # The setting exists so the rate can be tuned from configuration once somebody has
    # actually listened, without another code change.
    tts_voice_rate: int = 0

    # How many pyttsx3 synthesis worker *processes* one application process will run at once.
    #
    # `Pyttsx3TextToSpeech` isolates each synthesis call in its own spawned process -- see
    # app/speech/pyttsx3_worker.py for why: the native driver (SAPI5 on Windows, espeak-ng on
    # Linux) delivers completion through a callback that can outlive the Python engine object,
    # and no pyttsx3 lifecycle hook proves that callback has finished before the next call
    # reuses the same process-wide native handle. A fresh process per call makes that race
    # structurally impossible rather than merely unlikely.
    #
    # This cap is an in-memory `threading.BoundedSemaphore`, so it bounds concurrency *within
    # one application process only*. Running N gunicorn/uvicorn worker processes multiplies the
    # real ceiling to N x this number, and M replicas multiplies it again to N x M x this number
    # -- there is no cross-process or cross-replica coordination here. Size this per-process
    # value, and the deployment's process/replica count, with that multiplication in mind.
    tts_max_workers: int = 2

    # Hard wall-clock ceiling on one synthesis worker process, independent of (and bounded by)
    # the per-request `budget_seconds` in `SynthesizeRequest`. A worker that exceeds this is
    # terminated and, if that does not end it, killed -- see
    # `Pyttsx3TextToSpeech._run_isolated_synthesis`. Exists because a hung native driver call
    # cannot be interrupted any other way: it is a blocking C call, not Python code that checks
    # a flag.
    tts_worker_timeout_seconds: float = 20.0

    # The hard wall-clock ceiling on ONE logical AI operation -- every attempt, every retry,
    # every backoff and the one schema correction, added together (see app/ai/retry.py). It is
    # the only number in this system that was already a statement about how long a person will
    # wait: the Android client's NetworkModule sets readTimeout(300, SECONDS). Above it the
    # server is holding a request its own client has already abandoned, which is how F12-06's
    # stacked retries stayed invisible -- the client, not the server, was enforcing the server's
    # AI budget. It also sits above both the measured successful-call range (98.9-183.4s on this
    # project's local dev model) and the 240s per-attempt timeout below, so no normal success is
    # cut short. Raise via AI_TOTAL_BUDGET_SECONDS on slower hardware.
    ai_total_budget_seconds: int = 300

    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen3:8b"
    # A hardcoded 120s was too tight for larger structured-output calls (e.g. a multi-day
    # roadmap's task list) on modest dev hardware -- found via a live smoke test, not a
    # guess. Override via OLLAMA_TIMEOUT_SECONDS in .env if a given deployment needs more.
    ollama_timeout_seconds: int = 240

    # Production cloud provider (AI_PROVIDER=anthropic). Never hardcode a real key here --
    # this default is None so a misconfigured deployment fails loudly at first use rather
    # than silently trying an empty string. claude-sonnet-5 is the documented pick for
    # high-volume production workloads (vs. claude-opus-5's higher per-token cost) --
    # override via ANTHROPIC_MODEL in .env per-deployment if a different quality/cost
    # tradeoff is wanted (e.g. Opus for interview evaluation specifically, Haiku for cheap
    # extraction) -- see README "Production AI provider" for the full tradeoff.
    anthropic_api_key: Optional[str] = None
    anthropic_model: str = "claude-sonnet-5"
    # The Anthropic SDK's own default (10 minutes) has no app-level knob and is far longer
    # than this app's sync routes should ever tie up a threadpool worker for one AI call --
    # matches the explicit-timeout pattern OllamaProvider already uses. Override via
    # ANTHROPIC_TIMEOUT_SECONDS in .env if a given deployment needs more.
    anthropic_timeout_seconds: int = 120

    # Dev-only local STT for OllamaProvider.transcribe -- swap for a cloud STT provider
    # before real user testing (see CloudProvider note in README). Also the default model for
    # the VA-3 speech layer's faster-whisper adapter; ".en" in the name is what makes that
    # adapter declare English-only, because it is a property of the weights.
    whisper_model_size: str = "tiny.en"

    # VA-3 speech providers (app/speech). Default "none" on purpose: the text features must
    # work with voice switched off, and no provider has been measured well enough to be a
    # production default -- see docs/speech-provider-evaluation.md. Accepted values are in
    # app/speech/selection.py; an unknown name raises rather than falling back silently.
    stt_provider: str = "none"
    tts_provider: str = "none"

    upload_dir: str = "uploads"

    # STORAGE_PROVIDER=local (dev default, writes under upload_dir) or "s3" for production.
    # S3StorageProvider speaks the plain S3 API, so it works against real AWS S3 or any
    # S3-compatible service (Cloudflare R2, MinIO, Backblaze B2, DigitalOcean Spaces, ...)
    # -- which vendor to use in production hasn't been decided yet; set
    # STORAGE_S3_ENDPOINT_URL to point at whichever one is chosen (leave unset for AWS).
    storage_provider: str = "local"
    storage_s3_bucket: Optional[str] = None
    storage_s3_region: Optional[str] = None
    storage_s3_endpoint_url: Optional[str] = None
    storage_s3_access_key_id: Optional[str] = None
    storage_s3_secret_access_key: Optional[str] = None
    # The AWS account id that must own the bucket. Optional, and a safety guard rather than a
    # credential: when it is set, every S3 call carries it as ExpectedBucketOwner and the
    # service itself fails the request with 403 if the bucket is owned by anyone else. That
    # matters for erasure specifically, because bucket name, endpoint and region do not pin an
    # account -- a bucket deleted and re-created elsewhere, or a multi-tenant S3-compatible
    # endpoint, can present the same name under different ownership, and a delete sent there
    # would report success having erased nothing. Not a secret, but still kept out of logs and
    # reports: it identifies an account.
    storage_s3_expected_bucket_owner: Optional[str] = None

    # EMAIL_PROVIDER=console (dev default, logs the reset code instead of sending real
    # email) or "smtp" for production. SMTPEmailProvider speaks plain SMTP, so it works
    # with any SMTP-speaking service (Gmail app passwords, SendGrid/SES/Postmark/Mailgun
    # SMTP relays, ...) -- which vendor to use in production hasn't been decided yet.
    email_provider: str = "console"
    smtp_host: Optional[str] = None
    smtp_port: int = 587
    smtp_username: Optional[str] = None
    smtp_password: Optional[str] = None
    smtp_from_address: Optional[str] = None
    password_reset_token_expire_minutes: int = 15

    # TEST MODE Razorpay credentials (rzp_test_... key id, its matching secret). None means
    # subscriptions are unconfigured -- create_order fails loudly with a clear error rather
    # than silently trying an empty auth header, same "fail loudly on first use" pattern as
    # anthropic_api_key/STORAGE_S3_*/SMTP_* above. Never hardcode a real value here, and
    # never send razorpay_key_secret to the Android client -- only razorpay_key_id (the
    # publishable half Razorpay's own Checkout SDK requires client-side) is ever returned
    # from an API response (see /subscriptions/checkout).
    razorpay_key_id: Optional[str] = None
    razorpay_key_secret: Optional[str] = None
    # Separate from razorpay_key_secret above -- configured independently in the Razorpay
    # dashboard's Webhooks section, used only to verify X-Razorpay-Signature on inbound
    # webhook calls (see app/api/subscriptions.py's /webhook route). None means the webhook
    # route fails closed (503) rather than processing unauthenticated payloads.
    razorpay_webhook_secret: Optional[str] = None

    # JOB_PROVIDER selects the Job Hunt job source, exactly like storage_provider/
    # email_provider above. "none" (the default) is a real, deliberate state, not a broken
    # one: Job Hunt then answers with a specific "not configured" 503 that the Android client
    # renders as "Job Hunt isn't available yet". It must never degrade into an empty result
    # list, which would tell a student there are no jobs for them -- a claim about the labour
    # market that no unconfigured deployment has any evidence for.
    #
    # Both real options carry owner obligations that are NOT settled by setting a key here,
    # and are recorded in the Job Hunt audit report as owner decisions:
    #   * "adzuna"    -- commercial use beyond a 14-day evaluation requires written consent
    #                    from Adzuna, and each advert must be labelled "Jobs by Adzuna" with a
    #                    link back (developer.adzuna.com/docs/terms_of_service).
    #   * "careerjet" -- requires a partner account for the affiliate id, and contractually
    #                    requires sending each END USER's IP and user agent on every query,
    #                    which is a real privacy disclosure to a third party.
    #   * "jobvetta"  -- India-only coverage, and a hard ceiling of 50 requests per key per
    #                    UTC day shared by the whole deployment. That ceiling is a property of
    #                    the key, not of any student's plan: a premium subscription is
    #                    unlimited Job Hunt, and is still subject to it. See
    #                    app/services/job_hunt/provider_budget.py.
    job_provider: str = "none"
    adzuna_app_id: Optional[str] = None
    adzuna_app_key: Optional[str] = None
    # Adzuna is per-country; "in" is India. Changing this changes which market students see.
    adzuna_country: str = "in"
    careerjet_affid: Optional[str] = None
    careerjet_locale_code: str = "en_IN"
    # Bearer token for https://api.jobvetta.com/v1. Supplied through the environment only --
    # never committed, never logged, never returned to the client, and never given a
    # placeholder default here: a fake default would make an unconfigured deployment look
    # configured and turn "not set up" into a stream of 401s from the provider.
    jobvetta_api_key: Optional[str] = None

    # Comma-separated Host header allowlist (TrustedHostMiddleware, app/main.py). "*" (dev
    # default) accepts any Host -- fine locally, but a production deployment should set
    # this to its real domain(s) (e.g. "api.aiplacementos.com") to reject Host-header
    # spoofing/cache-poisoning attempts. TLS itself is terminated at the reverse proxy /
    # deployment platform (nginx, Render, Railway, an AWS ALB, ...), not by this app --
    # see README "HTTPS / network security" for the full picture, including why Uvicorn
    # needs --proxy-headers when run behind one of those.
    allowed_hosts: str = "*"

    # Off by default so enabling Firebase Admin never breaks an existing deployment that
    # hasn't set up a service account yet -- see app/core/app_check.py. When true, every
    # request (except the public /health*, /legal/* routes) must carry a valid
    # X-Firebase-AppCheck token (see NetworkModule.kt's AppCheckInterceptor on the Android
    # side) or is rejected with 401. Verification itself uses Google Application Default
    # Credentials (the standard GOOGLE_APPLICATION_CREDENTIALS env var pointing at a Firebase
    # service account JSON) -- there is no separate settings field for it, since that's
    # already how every other Google/Firebase client library in this ecosystem picks up
    # credentials, and duplicating it here would just be another place it could drift.
    firebase_app_check_enabled: bool = False

    # Encrypts provider access tokens and PKCE verifiers at rest (app/core/token_crypto.py).
    # A Fernet key: url-safe base64 of 32 random bytes. Unset is a legitimate state and means
    # "Professional Presence cannot store credentials", so the feature reports itself
    # unavailable instead of offering a Connect button that fails after the student has already
    # authorised on GitHub's site. It is NOT defaulted to anything: a default would be a
    # published encryption key, which is the same defect JWT_SECRET_KEY's `.env.example`
    # placeholder turned out to be. Generate with:
    #   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    # Rotating it does not lose student data -- stored tokens become undecryptable and those
    # connections need re-authorising, while all derived evidence is refetchable.
    token_encryption_key: Optional[str] = None

    # GitHub OAuth (Professional Presence). Both unset is a legitimate state and means the
    # feature reports itself unavailable rather than offering a Connect button that fails after
    # the student has already authorised on GitHub's site.
    #
    # The client secret exists ONLY here. It is never sent to the Android app, which receives a
    # finished authorization URL from this server and hands back only the authorization code --
    # so the app is never entitled to a secret it could leak by being decompiled.
    github_client_id: Optional[str] = None
    github_client_secret: Optional[str] = None
    # Where GitHub sends the student's browser after they approve. Must match the callback URL
    # registered on the GitHub OAuth App exactly, or GitHub refuses the authorisation with its
    # own error page before our code ever runs.
    #
    # Configured rather than derived from the incoming request's Host header. TrustedHostMiddleware
    # already constrains that header, but building a redirect target out of anything the caller
    # sends is how open redirects start, and this value is also the one thing that has to agree
    # with a setting held on GitHub's side -- so it belongs somewhere a human sets deliberately.
    github_oauth_redirect_uri: Optional[str] = None
    # Where the callback sends the browser once the connection is finished, to hand control back
    # to the Android app. Carries a result only -- never a token, code, state or verifier -- so a
    # hostile app registering the same scheme learns one boolean. See app/api/professional_presence.py.
    professional_presence_app_redirect: str = "aiplacementos://presence/callback"

    # Phase R1 (resume reliability / resource bounds). A resume is PDF-only (app/api/resumes.py
    # restricts Content-Type) and already capped at 10MB raw bytes -- none of that bounds how
    # many pages PyMuPDF will open and lay out, or how much text a page can yield, and a crafted
    # or merely huge PDF can be well under 10MB while containing hundreds of pages or a few pages
    # of pathologically dense text.
    #
    # Real student resumes/CVs are overwhelmingly 1-2 pages, occasionally 3; this project's own
    # README documents no existing resume page/length policy (grepped before picking a number --
    # see README's "no per-user resume-count or total-storage quota" entry, which flags the count
    # cap below as a known, deliberately-deferred gap, not this one). 12 pages is generous enough
    # to cover an academic CV with publications or a multi-project portfolio while still rejecting
    # anything that looks like abuse rather than a resume.
    resume_max_pdf_pages: int = 12

    # A dense real resume page runs a few thousand characters; 12 pages of that is still well
    # under 50,000. This is deliberately a *document-wide* total, not a per-page cap, so it also
    # catches a PDF that stays within resume_max_pdf_pages but packs pathological amounts of text
    # onto a handful of pages.
    resume_max_extracted_text_chars: int = 50_000

    # The wall-clock budget given to ONE PDF parse, running in its own subprocess (see
    # app/services/resume_parsing.py) -- a real resume parses in well under a second, so this is
    # a ceiling for a pathological or malformed file, not a figure tuned against real timings.
    # Deliberately enforced by killing a subprocess rather than cancelling an awaitable: a
    # thread running synchronous PyMuPDF code cannot be interrupted from outside it, so a
    # threaded/asyncio timeout would abandon the thread without stopping its CPU or memory use.
    # app/ai/retry.py's AIOperationBudget hit the identical limitation on the AI path ("a thread
    # that is never scheduled cannot raise one either") and could only bound the next call, not
    # the current one -- a subprocess is the one thing in CPython that can actually be killed.
    resume_parse_timeout_seconds: float = 30.0

    # How many of those parser subprocesses may run at once, system-wide, in this process.
    # Mirrors the reasoning already applied to the Postgres pool in app/database/session.py
    # (explicit rather than left to an implicit default that happens to work): each subprocess
    # is a full PyMuPDF/MuPDF process, so an unbounded number of concurrent uploads could fork
    # the host's memory many times over. 4 is conservative relative to Starlette's default
    # threadpool (up to 40 workers) -- most of those workers are never doing a PDF parse at any
    # given instant -- while still letting a few uploads genuinely overlap.
    resume_parse_max_concurrency: int = 4

    # README's production-readiness log (item 17) names this exact gap explicitly: "no per-user
    # resume-count... quota... flagged as a real gap but a bigger design decision (what's the
    # right cap, does deleting free up quota)". No prior number exists to inherit. Picked from
    # the product's own behaviour: uploads are already rate-limited to 10/hour
    # (app/api/resumes.py), and the feature's point is letting a student keep several resume
    # versions to compare ATS scores -- 20 is generous enough to never bind that legitimate use
    # (it would take weeks of sustained uploads at the rate limit's ceiling to reach it) while
    # still bounding unbounded long-term accumulation. Deleting a resume frees its slot (see
    # app/models/resume_slot_claim.py).
    resume_max_per_profile: int = 20

    # Phase M2 (DOCX ingestion). A DOCX is a ZIP package, so "how big can the file be" and
    # "how big can it get once decompressed" are two different questions -- the 10MB upload
    # cap in app/api/resumes.py answers the first, these answer the second, third and fourth.
    #
    # A real resume DOCX -- document.xml, styles.xml, [Content_Types].xml, a few rels/theme/
    # font-table parts, docProps, and perhaps one or two small embedded images -- sits well
    # under 20 parts. 50 leaves headroom for a document with several images while still
    # rejecting an entry-flood (thousands of near-empty members), which costs real time and
    # memory for zipfile to index via its central directory before a single byte is read.
    resume_max_docx_entries: int = 50

    # The sum of every entry's *actual* decompressed bytes, counted while streaming (never
    # trusted from the ZIP's own declared `file_size`, which an attacker controls) -- see
    # app/services/resume_docx_parsing.py. A resume with a couple of megapixel photos
    # decompresses to a few MB at most; 20MB is generous for that while still bounding a
    # package that would otherwise claim gigabytes from a handful of compressed KB.
    resume_max_docx_total_uncompressed_bytes: int = 20_000_000

    # The same streaming cap, applied per entry, so one pathological member cannot alone
    # consume the whole archive-wide budget before the running total even has a chance to
    # catch it -- defense in depth alongside the total above, not a replacement for it.
    resume_max_docx_entry_uncompressed_bytes: int = 10_000_000

    # Decompressed-to-compressed ratio, measured against the same actually-counted bytes.
    # Ordinary XML resume content compresses maybe 5-10x; even a repetitive but legitimate
    # document rarely clears a few dozen. Classic zip-bomb constructions run into the
    # thousands, so 100x is comfortably above any real document while still catching those.
    resume_max_docx_compression_ratio: int = 100

    # A ceiling on the number of paragraph/table-cell nodes walked while extracting text,
    # checked while accumulating (same discipline as resume_max_extracted_text_chars below).
    # Needed because a document built almost entirely of empty paragraphs would cost real CPU
    # walking the tree without ever tripping the character-count limit, which only measures
    # the text those nodes contain. A dense multi-page CV with tables runs to a few hundred
    # such nodes; 20,000 is far above that and only bounds genuine structural abuse.
    resume_max_docx_structure_nodes: int = 20_000

    # Reuses resume_max_extracted_text_chars (not a separate constant): the extracted text
    # feeds the same AI-parsing and ATS pipeline regardless of which format it came from, so
    # one shared ceiling is both simpler and keeps both formats to the same downstream cost.

    # Mirrors resume_parse_max_concurrency's reasoning exactly, as its own independently
    # tunable knob: each DOCX parse also runs in its own subprocess (see
    # app/services/resume_docx_parsing.py), so this bounds how many of those -- separately
    # from how many PDF-parser subprocesses -- may be alive at once.
    resume_docx_parse_max_concurrency: int = 4

    @field_validator("tts_max_workers")
    @classmethod
    def _validate_tts_max_workers(cls, value: int) -> int:
        """At least one worker, or every isolated synthesis call would wait forever.

        `threading.BoundedSemaphore` already raises `ValueError` for a non-positive value --
        but only lazily, the first time `_process_worker_slots()` constructs it on the first
        real synthesis call (see `app/speech/pyttsx3_tts.py`), long after a misconfigured
        `TTS_MAX_WORKERS=0` was read from the environment. Failing at startup instead turns a
        deploy-time typo into an import-time error rather than a confusing failure on the
        first voice request a user makes.
        """
        if value < 1:
            raise ValueError("tts_max_workers must be at least 1")
        return value

    @field_validator("tts_worker_timeout_seconds")
    @classmethod
    def _validate_tts_worker_timeout_seconds(cls, value: float) -> float:
        """A non-positive timeout would make every isolated synthesis call time out instantly.

        `Deadline` already enforces the same constraint on `budget_seconds` in its own
        constructor (see `app/speech/contracts.py`) and raises immediately rather than lazily
        -- this setting gets the same treatment, for the same reason: fail at startup, not on
        the first request.
        """
        if value <= 0:
            raise ValueError("tts_worker_timeout_seconds must be greater than zero")
        return value

    @field_validator("database_url")
    @classmethod
    def _normalise_postgres_scheme(cls, value: str) -> str:
        """Accept the `postgres://` URL every managed provider hands out.

        SQLAlchemy dropped that alias in 1.4 and answers it with
        `NoSuchModuleError: Can't load plugin: sqlalchemy.dialects:postgres` -- verified against
        the pinned 2.0.52. Render, Heroku and several others still present exactly that form as
        the connection string to copy, so pasting the value the dashboard gives you takes the
        application down at import with an error that names a SQLAlchemy plugin and says nothing
        about the URL being the problem.

        Rewriting the scheme is safe because `postgres://` has no other meaning: it is the same
        database, the same driver and the same credentials, spelled the way the provider spells
        it. Doing it here rather than in the deployment notes means it cannot be forgotten under
        pressure, and it happens before validate_for_production() reads the value, so the
        SQLite guard still sees the real scheme.
        """
        if value.startswith("postgres://"):
            return "postgresql+psycopg2://" + value[len("postgres://"):]
        return value


settings = Settings()

# Hosts that only ever resolve to the API process's own machine/container. Matched on the URL
# host specifically (not a substring of the whole URL) so a legitimate deployment whose real
# Ollama host merely *contains* one of these strings isn't caught.
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}


def _is_loopback_url(url: str) -> bool:
    host = urlparse(url).hostname
    if host is None:
        return False
    host = host.strip("[]").lower()
    # 127.0.0.0/8 as a whole, not just 127.0.0.1 -- 127.1 and 127.0.1.5 are equally loopback.
    return host in _LOOPBACK_HOSTS or host.startswith("127.")


# Every value of JWT_SECRET_KEY that appears somewhere public in this repository.
#
# Checking only against the code default was not enough, and the gap was the *likeliest*
# production mistake rather than an exotic one: `.env.example` ships its own placeholder, so
# copying that file to `.env`, filling in the database URL and deploying produced a signing key
# that is readable by anyone who can see the repo -- and that sailed past a guard comparing
# against a different string. Anyone could then mint a token for any user.
#
# Any new placeholder written into a committed file belongs in this set.
#: Speech adapters that exist for local development only. Both settings default to "none", so
#: these are opt-in; `validate_for_production` refuses them outside development because the
#: owner's decision keeps every production speech provider unapproved.
_DEVELOPMENT_ONLY_STT = frozenset({"faster-whisper"})
_DEVELOPMENT_ONLY_TTS = frozenset({"pyttsx3"})

_PUBLISHED_JWT_SECRETS = frozenset(
    {
        "dev-only-insecure-secret-change-in-production",  # Settings default
        "change-me-in-production",  # .env.example
        "changeme",
        "secret",
        "test",
    }
)

# A floor, not a strength test. It cannot tell a good secret from a bad one -- it only catches
# a value nobody could have generated randomly and meant.
_MIN_JWT_SECRET_LENGTH = 32


def validate_for_production() -> None:
    """Called once at app startup (app/main.py). Every secret-shaped setting
    (ANTHROPIC_API_KEY, STORAGE_S3_*, SMTP_*) already fails loudly on first real use if left
    unconfigured -- their provider classes raise immediately (AnthropicProvider,
    S3StorageProvider, SMTPEmailProvider). The checks below cover settings that instead have
    a *safe-looking but production-unsafe* default -- nothing else would ever complain about
    them, so a production deployment could silently start in a state every dev checkout of
    this codebase also starts in: an insecure hardcoded JWT secret, reset codes logged in
    plaintext (EMAIL_PROVIDER=console), or verbose DEBUG-level logging left on.

    Skips only for the one known-safe non-production value ("development", the default for
    every dev checkout and the whole test suite) rather than checking `== "production"` --
    a deployment misconfigured with a typo'd ENVIRONMENT ("Production", "prod", ...) used to
    fail *open* here (silently skip every check below) rather than fail *closed*. There is no
    "staging"/"test" environment concept in this app yet; if one is added later, it needs an
    explicit exemption added here too."""
    if settings.environment == "development":
        return
    if settings.jwt_secret_key in _PUBLISHED_JWT_SECRETS or len(settings.jwt_secret_key) < _MIN_JWT_SECRET_LENGTH:
        raise RuntimeError(
            "JWT_SECRET_KEY is a published placeholder or too short to be a real secret -- "
            "set a real, random secret before running in production, e.g.: "
            'python -c "import secrets; print(secrets.token_urlsafe(64))"'
        )
    if settings.email_provider == "console":
        # ConsoleEmailProvider logs password reset codes in plaintext (app/email/
        # console_provider.py) -- fine for local dev where nothing else can receive the
        # code, but in production that would put every user's reset code straight into
        # application logs.
        raise RuntimeError(
            "EMAIL_PROVIDER is still 'console' (logs reset codes in plaintext) -- set "
            "EMAIL_PROVIDER=smtp and the SMTP_* settings before running in production."
        )
    if settings.debug:
        # settings.debug also controls the app's own logging verbosity (app/core/
        # logging.py) -- DEBUG-level logging in production is noisier than intended, not a
        # direct secrets leak by itself, but combined with any future debug-only logging
        # it's a control worth enforcing explicitly rather than trusting it was remembered.
        raise RuntimeError("DEBUG is still true -- set DEBUG=false before running in production.")
    if settings.allowed_hosts == "*":
        # TrustedHostMiddleware (app/main.py) accepts any Host header when this is "*" --
        # fine locally, but in production it allows Host-header spoofing / cache-poisoning
        # attempts. Same fail-closed treatment as the three checks above rather than relying
        # on a deployment remembering to set it.
        raise RuntimeError(
            "ALLOWED_HOSTS is still '*' -- set it to your real production domain(s) "
            '(comma-separated, e.g. "api.aiplacementos.com") before running in production.'
        )
    if settings.database_url.startswith("sqlite"):
        # The most destructive default in this file, and the quietest. DATABASE_URL defaults to
        # a local SQLite file, so a deployment where the variable is unset, misspelled, or
        # attached to the wrong environment group does not fail -- it starts perfectly, creates
        # app.db inside the container, and serves real traffic from it.
        #
        # Nothing downstream notices. /health/ready reports "database": "reachable" and
        # "schema": "current", because SQLite genuinely is reachable and alembic genuinely did
        # migrate it. Signups succeed, logins succeed, resumes upload. Then the next deploy
        # replaces the container and every account created since the last one is gone, with no
        # error at any point and no backup to restore from -- the managed PostgreSQL sitting
        # alongside was simply never connected to.
        #
        # Grouped with the storage check below: both are dev defaults that silently destroy
        # production data rather than failing, which is what makes them worth a startup guard
        # at all. This is the more severe of the two -- it loses the accounts themselves.
        raise RuntimeError(
            f"DATABASE_URL is still SQLite ({settings.database_url!r}) -- production data would "
            "be written to a file inside the container and destroyed by the next deploy, while "
            "/health/ready still reports the database as reachable. Set DATABASE_URL to the "
            "PostgreSQL connection string, e.g. "
            "postgresql+psycopg2://USER:PASSWORD@HOST:5432/DBNAME"
        )
    if settings.storage_provider == "local":
        # The same class as the checks above, and the most expensive one to discover late.
        # LocalStorageProvider's own docstring already says it is unsuitable for production --
        # "files vanish on redeploy/container restart and aren't shared across multiple app
        # instances" -- but nothing enforced it, and STORAGE_PROVIDER defaults to "local", so a
        # deployment that simply never set it starts cleanly and accepts uploads for as long as
        # the container lives.
        #
        # What makes it worth failing startup over rather than logging: the loss is silent and
        # one-directional. `save()` mkdirs and writes happily, the Resume row is committed with
        # a key, and the API returns 200. The file is then destroyed by the next deploy while
        # the row survives pointing at it -- so the failure surfaces later, to a student, as a
        # resume that cannot be opened or re-analysed, with the original upload gone for good.
        # Every ATS check, JD match and evidence signal derived from resumes rests on this.
        #
        # STORAGE_PROVIDER=s3 needs no check here: S3StorageProvider raises on construction
        # when its bucket/credentials are missing, which is the "fails loudly on first real
        # use" treatment this function's docstring describes.
        raise RuntimeError(
            "STORAGE_PROVIDER is still 'local' (files are written to the container filesystem) "
            "-- uploaded resumes would be destroyed by the next deploy or restart while their "
            "database rows survive pointing at them. Set STORAGE_PROVIDER=s3 with "
            "STORAGE_S3_BUCKET / STORAGE_S3_REGION / STORAGE_S3_ACCESS_KEY_ID / "
            "STORAGE_S3_SECRET_ACCESS_KEY (any S3-compatible service works; set "
            "STORAGE_S3_ENDPOINT_URL for a non-AWS one) before running in production."
        )
    if settings.ai_provider == "ollama" and _is_loopback_url(settings.ollama_base_url):
        # Same failure class as the test-mode Razorpay key below, and the same reason it needs
        # an explicit check: nothing else complains. AI_PROVIDER defaults to "ollama" and
        # OLLAMA_BASE_URL defaults to localhost, so a deployment that simply never set either
        # starts cleanly, then fails every AI call with a connection error -- and every call
        # site in app/services/ catches AIGenerationError and falls back to hand-authored
        # template text, so the API keeps returning 200s with generic content forever. Career
        # Path, Project Builder, Recruiter Attack, JD prep and answer grading would all
        # silently degrade for every user with no startup error and no 5xx to alert on.
        #
        # Deliberately NOT "ollama is forbidden in production": a genuinely self-hosted Ollama
        # is a legitimate topology. Only the un-overridden dev default (loopback) fails here.
        raise RuntimeError(
            "AI_PROVIDER is 'ollama' with OLLAMA_BASE_URL still pointing at localhost "
            f"({settings.ollama_base_url}) -- nothing on the API host will answer there in "
            "production, and every AI feature would silently fall back to generic template "
            "text instead of failing loudly. Either set AI_PROVIDER=anthropic (with "
            "ANTHROPIC_API_KEY), or, if you genuinely self-host Ollama, set OLLAMA_BASE_URL "
            "to its real reachable address (a hostname or service address the API can dial) "
            "-- from inside a container, localhost is the API container itself, not Ollama."
        )
    if settings.stt_provider in _DEVELOPMENT_ONLY_STT or settings.tts_provider in _DEVELOPMENT_ONLY_TTS:
        # The owner's standing decision is that speech adapters stay development-only: no
        # production STT or TTS provider is approved. Both settings default to "none", so a
        # production deployment cannot acquire one by accident -- but it could acquire one by
        # copying a developer's .env, and nothing else would complain. The adapters themselves
        # are the reason this must fail closed: faster-whisper runs CPU inference inside the
        # request path, and pyttsx3 drives a host speech engine that is Windows-only as used
        # here and unproven on Linux (tests/unit/test_tts_linux_contract.py skips, saying so).
        raise RuntimeError(
            "STT_PROVIDER/TTS_PROVIDER are set to development-only speech adapters "
            f"(stt={settings.stt_provider!r}, tts={settings.tts_provider!r}) and no production "
            "speech provider has been approved. Leave both at 'none' outside development, or "
            "obtain approval for a production provider first."
        )
    if settings.razorpay_key_id is not None and settings.razorpay_key_id.startswith("rzp_test_"):
        # Unlike the checks above, a missing/None razorpay_key_id is left alone here -- that
        # already fails loudly on first real use (subscription_service's own "Razorpay is not
        # configured" error), matching the same "fail loudly on first use" treatment this file's
        # own docstring already applies to ANTHROPIC_API_KEY/STORAGE_S3_*/SMTP_*. What has no
        # such safety net is a *configured* key that's silently still in test mode: a
        # `rzp_test_...` key id surviving into a production deployment would accept real user
        # traffic while every "payment" is actually a free Razorpay test-mode transaction --
        # the checkout would appear to work end-to-end while collecting no real money.
        raise RuntimeError(
            "RAZORPAY_KEY_ID is still a test-mode key ('rzp_test_...') -- set it to your real "
            "live-mode key ('rzp_live_...') before running in production."
        )
    if settings.razorpay_key_id is not None and not settings.razorpay_webhook_secret:
        # Same "nothing else complains" class as the two checks above. app/api/subscriptions.py
        # fails the webhook closed when this is unset -- correctly, since without the secret it
        # cannot tell Razorpay from anyone who finds the URL -- but that means EVERY webhook
        # call gets a 503. Razorpay's payment.captured callback is the path that survives the
        # client never coming back (app closed, network dropped, browser killed mid-redirect),
        # so with payments configured and this missing, a student can be charged for real and
        # never receive premium, with nothing failing at startup to warn anyone. Checkout and
        # the client-side verify would both look fine in testing.
        raise RuntimeError(
            "RAZORPAY_KEY_ID is configured but RAZORPAY_WEBHOOK_SECRET is not -- the webhook "
            "endpoint fails closed (503) without it, so any payment whose client never "
            "returns would be charged and never activate. Set the webhook secret from the "
            "Razorpay dashboard's webhook configuration before running in production."
        )
    if settings.token_encryption_key:
        # Exactly the Razorpay treatment above, and for the same reason. An UNSET key is left
        # alone: it means Professional Presence is switched off, the feature says so, and
        # token_crypto raises on first real use -- the "fails loudly on first use" category
        # this function's docstring describes. What has no safety net is a key that is *set*
        # but malformed, because nothing reads it until a student has already been sent to
        # GitHub, authorised there, and been redirected back. The failure would land after the
        # irreversible part of the flow, on a screen the student cannot retry their way out of,
        # and it would land on every student at once.
        #
        # Local import: token_crypto imports `settings` from this module, so importing it at
        # module scope would be circular. Same pattern as app/api/deps.py's require_premium.
        from app.core import token_crypto

        if not token_crypto.is_configured():
            raise RuntimeError(
                "TOKEN_ENCRYPTION_KEY is set but is not a valid Fernet key, so provider "
                "credentials could not be encrypted or read -- every GitHub connection would "
                "fail after the student had already authorised on GitHub. Generate a real key "
                'with: python -c "from cryptography.fernet import Fernet; '
                'print(Fernet.generate_key().decode())" (or leave it unset to disable '
                "Professional Presence entirely)."
            )
    if settings.github_client_id:
        # Same shape as the Razorpay webhook-secret check directly above: an unset client id
        # means the feature is off and nothing complains, but a HALF-configured one fails only
        # after a student has been sent to GitHub, approved the consent screen, and been
        # redirected back -- past the point they can retry their way out of, and for everyone at
        # once. Each of the three below is individually sufficient to break the flow at exactly
        # that moment, so each is checked.
        if not settings.github_client_secret:
            raise RuntimeError(
                "GITHUB_CLIENT_ID is configured but GITHUB_CLIENT_SECRET is not -- the "
                "authorization code could never be exchanged, so every student would approve "
                "on GitHub and then land on a failure. Set it from the GitHub OAuth App's "
                "settings page, or unset GITHUB_CLIENT_ID to disable the feature."
            )
        if not settings.github_oauth_redirect_uri:
            raise RuntimeError(
                "GITHUB_CLIENT_ID is configured but GITHUB_OAUTH_REDIRECT_URI is not -- GitHub "
                "rejects an authorization request whose redirect_uri does not match the one "
                "registered on the OAuth App. Set it to this deployment's callback URL, e.g. "
                "https://api.example.com/professional-presence/connections/github/callback"
            )
        if not settings.github_oauth_redirect_uri.startswith("https://"):
            # The authorization code arrives as a query parameter on this URL. Over plain HTTP
            # it is readable by anything on the path, and a code plus a leaked client secret is
            # a complete account connection. GitHub permits http for localhost during
            # development; production has no such excuse.
            raise RuntimeError(
                "GITHUB_OAUTH_REDIRECT_URI is not https -- the authorization code travels as a "
                f"query parameter on that URL ({settings.github_oauth_redirect_uri!r}), so it "
                "would be exposed in transit. Use an https callback URL in production."
            )
        if not settings.token_encryption_key:
            # Reaches further than the feature: without a key the PKCE verifier cannot be
            # stored, so authorisation cannot even begin. Better to say so at boot than to
            # serve a Connect button that raises on first use.
            raise RuntimeError(
                "GITHUB_CLIENT_ID is configured but TOKEN_ENCRYPTION_KEY is not -- GitHub "
                "access tokens and PKCE verifiers could not be encrypted, and storing them in "
                "plaintext is not an accepted fallback. Generate a key with: "
                'python -c "from cryptography.fernet import Fernet; '
                'print(Fernet.generate_key().decode())"'
            )

    # Last, because it is the only check here about something OUTSIDE this process. Everything
    # above reads a `Settings` field; this reads the real environment, deliberately.
    #
    # FORWARDED_ALLOW_IPS is Uvicorn's variable, not this app's, and the distinction matters:
    # `Settings` loads `.env` (see model_config above) and Uvicorn does not. A value written
    # only into `.env` would satisfy a pydantic-backed check while Uvicorn kept its own
    # default -- the guard would pass and prove nothing. So this reads os.environ, which is
    # exactly what the server process will see.
    #
    # What this covers, precisely: a production start whose environment does not state a
    # trusted-proxy policy, or states an unsafe or unparseable one. What it does NOT cover: a
    # command line that contradicts the environment. `uvicorn --forwarded-allow-ips="*"` wins
    # over this variable inside Uvicorn, and ProxyHeadersMiddleware wraps the ASGI app from
    # outside, so nothing running in here can observe it. That hole is closed by not having a
    # second way to start the server -- see app/server.py, which takes no proxy arguments at
    # all -- and not by this check. Do not describe this guard as protection against a CLI
    # override; it is protection against an absent or wrong policy.
    fault = forwarded_allow_ips_fault(os.environ.get(FORWARDED_ALLOW_IPS_ENV))
    if fault is not None:
        raise RuntimeError(
            f"{fault} Client IP resolution feeds the authentication rate limits "
            "(app/core/rate_limit.py), so getting this wrong either hands every attacker a "
            "fresh login quota per request or collapses the whole user base into one bucket. "
            "The approved start is `python -m app.server` (app/server.py, which the "
            "systemd unit's ExecStart runs), which sets this policy itself -- so the normal fix is to use "
            "it rather than to set this variable anywhere. If you are deliberately starting "
            "the server some other way, export "
            f"{FORWARDED_ALLOW_IPS_ENV}={TRUSTED_PROXY_IPS!r} in that process's own "
            "environment, and note that this check cannot see a conflicting Uvicorn command "
            "line: see docs/PRODUCTION_DEPLOYMENT.md section 28.2."
        )


#: The only trusted-proxy value this deployment topology permits, as a bare address.
#:
#: Internet -> Nginx -> Uvicorn on 127.0.0.1:8000, all on one host. Nginx is the only thing
#: that can reach Uvicorn, so the set of addresses allowed to speak for a client is exactly
#: one loopback address. It is written here rather than inferred so that a reviewer can see
#: the policy, and so `app/server.py` and this guard cannot drift apart.
TRUSTED_PROXY_IPS = "127.0.0.1"

#: Rejected outright rather than range-checked. `0.0.0.0/0` and `::/0` are every address;
#: `127.0.0.0/8` is wider than the one proxy that exists. A CIDR is never correct for a
#: single-proxy same-host topology, so the guard refuses the whole shape.
FORWARDED_ALLOW_IPS_ENV = "FORWARDED_ALLOW_IPS"


def forwarded_allow_ips_fault(raw: Optional[str]) -> Optional[str]:
    """Why `raw` is not an acceptable trusted-proxy policy, or None if it is.

    Pure and string-in/string-out so the whole decision table is testable without starting a
    server or setting process state. `validate_for_production` turns a fault into a startup
    failure; `app/server.py` uses the same function to check what it is about to hand Uvicorn.

    This deliberately does NOT reproduce Uvicorn's parsing. `uvicorn.middleware.proxy_headers`
    puts anything it cannot parse as an address or network into a set of string literals and
    carries on -- its own source comment says "it is not possible for the user to know they
    provided a malformed IP type - this may lead to unexpected / difficult to debug
    behaviour". A literal can never equal a parsed client address, so a typo such as
    `127.0.0..1` or `127.0.0.1/33` silently trusts *nothing*: every request then appears to
    come from Nginx, every unauthenticated caller shares one rate-limit bucket, and login
    caps at 5/minute for the entire user base. That is an outage shaped like an attack, and it
    is the reason this guard parses strictly and refuses rather than warning.
    """
    if raw is None:
        return (
            f"{FORWARDED_ALLOW_IPS_ENV} is not set. Uvicorn would fall back to its own "
            f"default, which happens to be {TRUSTED_PROXY_IPS!r} today -- but a trusted-proxy "
            "policy that is only correct by accident is not a policy. Set it explicitly."
        )
    if not raw.strip():
        return f"{FORWARDED_ALLOW_IPS_ENV} is set but empty, which trusts nothing and no-one."

    entries = [entry.strip() for entry in raw.split(",")]

    if any(not entry for entry in entries):
        return (
            f"{FORWARDED_ALLOW_IPS_ENV}={raw!r} contains an empty entry (a stray or trailing "
            "comma). Uvicorn would treat it as an unparseable literal and trust nothing."
        )
    if "*" in entries:
        return (
            f"{FORWARDED_ALLOW_IPS_ENV}={raw!r} contains '*', which trusts every peer. "
            "Uvicorn then takes the LEFTMOST X-Forwarded-For value -- the one the caller "
            "chose -- as the client address, so any attacker can set their own rate-limit "
            "key and rotate it per request. Every IP-keyed limit, including login, signup and "
            "password reset, stops applying to anybody. This is never acceptable, not even "
            "temporarily, and not behind another proxy."
        )
    for entry in entries:
        if "/" in entry:
            try:
                network = ipaddress.ip_network(entry, strict=False)
            except ValueError:
                return (
                    f"{FORWARDED_ALLOW_IPS_ENV}={raw!r} contains {entry!r}, which is not a "
                    "valid network. Uvicorn would keep it as a string literal and trust "
                    "nothing, with no error."
                )
            if network.num_addresses > 1:
                return (
                    f"{FORWARDED_ALLOW_IPS_ENV}={raw!r} contains the range {entry!r}, which "
                    f"covers {network.num_addresses} addresses. This topology has exactly one "
                    f"proxy, on the same host, so the policy is the single address "
                    f"{TRUSTED_PROXY_IPS!r}. A range is either wider than the proxy or -- for "
                    "0.0.0.0/0 and ::/0 -- every address on the internet."
                )
            return (
                f"{FORWARDED_ALLOW_IPS_ENV}={raw!r} uses CIDR notation for a single host. "
                f"Write the bare address {TRUSTED_PROXY_IPS!r} instead, so that what is "
                "configured reads the same as the policy it implements."
            )
        try:
            address = ipaddress.ip_address(entry)
        except ValueError:
            return (
                f"{FORWARDED_ALLOW_IPS_ENV}={raw!r} contains {entry!r}, which is not a valid "
                "IP address. Uvicorn would keep it as a string literal, match it against no "
                "client, and trust nothing -- silently."
            )
        if str(address) != TRUSTED_PROXY_IPS:
            return (
                f"{FORWARDED_ALLOW_IPS_ENV}={raw!r} trusts {entry!r}, which is not this "
                f"topology's proxy. Uvicorn is reachable only on 127.0.0.1:8000, so the only "
                f"peer that can ever speak for a client is {TRUSTED_PROXY_IPS!r}. If the "
                "proxy has genuinely moved to another host, that is a different topology: "
                "change this policy deliberately, in one place, and re-run the proxy tests."
            )
    if entries != [TRUSTED_PROXY_IPS]:
        return (
            f"{FORWARDED_ALLOW_IPS_ENV}={raw!r} lists {len(entries)} entries. One proxy "
            f"exists, so the policy is exactly {TRUSTED_PROXY_IPS!r} and nothing else."
        )
    return None
