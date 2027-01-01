"""The OCR page extraction token follows a hand-raised generation, not file bytes (fully synthetic)."""
import hashlib
import importlib
import inspect

import pytest

import request_vocabulary

import attachment_extraction
import extract_llm
import extract_llm_source_contract
import inference_version

# Sources whose edit can change what page extraction stores for the same page text. The shared
# engine's part is the set that already decides when a held post is tried again (the prompt, schema
# and engine, the rule and medication hints, the frozen context frame, the clinical interpretation,
# validation and quality code); this route adds its own call of the engine, its validation of a
# stored result and the correction notes it puts into the prompt.
OWN = frozenset({'attachment_inference', 'attachment_extraction', 'attachment_feedback'})
BOUND = extract_llm_source_contract._HOLD_SOURCES | OWN

# Every other loaded source: an edit of one of these is not asked about, apart from the definitions in
# PINNED below. A change there that does alter the stored result raises GENERATION by hand all the
# same. A source added to the loaded set fails the test below until it is placed in one of the two.
UNBOUND = frozenset({
    # extraction scheduling, selection, storage, leases, provenance, transport and limits
    'extract_llm', 'extract_llm_admission', 'extract_llm_call_context', 'extract_llm_carry',
    'extract_llm_context', 'extract_llm_errors', 'extract_llm_prepare', 'extract_llm_progress',
    'extract_llm_proofs', 'extract_llm_provider', 'extract_llm_qc', 'extract_llm_resident',
    'extract_llm_runner', 'extract_llm_pass_guards', 'extract_llm_selection', 'extract_llm_source_contract', 'extract_llm_store',
    'extraction_provenance', 'extraction_refresh', 'drug_map',
    # OCR text and its identity (the page text is bound by its own source binding), paid-response
    # bookkeeping, resumable leaves and the readers of stored page results
    'attachment_ocr', 'ocr_model_contract', 'original_source_keys', 'attachment_cloud_identity',
    'attachment_paid_results', 'attachment_inference_checkpoints', 'attachment_observation_seeds',
    # local and cloud transport, admission, accounting (a cloud result carries its provider contract)
    'local_llm', 'llm_retry', 'llm_availability', 'cloud_client', 'anthropic_client', 'openai_client',
    'cloud_inference', 'cloud_policy', 'cloud_backlog', 'cloud_history_scope', 'cloud_send_admission',
    'cloud_usage_accounting',
    # storage, configuration, locks and collection state
    'bounded_http', 'history_walk', 'homecare_module_config', 'initial_import_state', 'mcs_config', 'mcs_queries', 'mcs_util', 'mcs_values',
    'patient_read_scope', 'patient_state_configuration', 'patient_state_contract', 'pharmacy_patient_state',
    # request-addressee vocabulary: its prompt tokens and the unknown token reach the prompt and the
    # validator only through values already bound into the prompt text and frame contracts, so the file
    # is unbound like the other constant carriers; its table itself is pinned in PINNED_VALUES below.
    'request_vocabulary',
    'safe_io', 'self_identity', 'writer_lock', 'inference_dependency_loss',
    # patient context, rollup and measurements: they read page results
    'patient_context_artifacts', 'patient_context_plan', 'patient_context_quality_controller',
    'patient_context_quality_identity', 'patient_context_quality_receipts', 'patient_context_refresh',
    'patient_context_refresh_readiness', 'patient_context_refresh_sources', 'patient_context_refresh_state',
    'patient_context_scan', 'patient_context_scan_limits', 'patient_context_schedule', 'patient_context_selection',
    'patient_context_state',
    'patient_priority', 'patient_readiness_witness', 'rollup_builder', 'measurement_sources',
    'measurement_timeline',
    # semantic analysis of posts
    'semantic_assembly', 'semantic_assessment', 'semantic_audit', 'semantic_candidate',
    'semantic_drain_accounting', 'semantic_due_selection', 'semantic_fact_stages', 'semantic_jev',
    'semantic_job_processor', 'semantic_loops', 'semantic_notice', 'semantic_projection', 'semantic_render',
    'semantic_reprocess', 'semantic_runtime', 'semantic_scheduler_state', 'semantic_send_gate',
    'semantic_store', 'semantic_summary_stages', 'semantic_transport', 'semantic_usage_receipts',
    'semantic_v4', 'semantic_v4_cohort',
    # sources moved out of the files above by responsibility splits
    'semantic_job_run', 'semantic_job_assessment', 'semantic_job_summary', 'semantic_job_audit',
    'semantic_job_promotion', 'cloud_circuit', 'semantic_jev_window', 'semantic_audit_rules',
    'semantic_projection_provenance', 'semantic_request_following',
    'rollup_source_pages', 'rollup_vitals', 'rollup_request_replies',
    'extraction_predicates', 'medication_queries', 'karte_summary_queries',
    'cloud_profile_contract', 'cloud_request_guard', 'cloud_usage_record', 'cloud_usage_tally',
    'cloud_backlog_codes', 'cloud_backlog_pool', 'cloud_backlog_locks',
    'patient_context_refresh_selection', 'patient_context_refresh_unit', 'patient_context_scan_snapshot',
    'patient_context_refresh_work', 'patient_context_refresh_save',
})

# The bytes of every bound source reviewed for the current generation. An edit of a bound source
# fails the test below until it is classified:
# - the edit changes what page extraction stores: raise attachment_extraction.GENERATION and
#   REVIEWED_GENERATION, and record the new digest. Every stored page is then extracted again;
# - the edit keeps that output (comments, renames, refactors, scheduling, speed): record the new
#   digest only. Stored page results stay current after the release.
#
# The shared part (extract_llm_source_contract._HOLD_SOURCES) also decides whether a held post can
# end differently when it is run again. An edit of it that can raise HOLD_EPOCH and
# REVIEWED_HOLD_EPOCH too: every held post is then run again once. Holds no longer follow file bytes.
#
# No binding of a post follows these bytes either (inference_version and patient_state_context
# included): its stored result, checkpoints, frozen context and paid cloud answers are bound by
# extract_llm_context._chunk_context and _context_contract to the versions, the prompt head and
# schema, the model and the source. An edit that changes what a post stores raises
# inference_version.CURRENT_VERSION, EXTRACT_VERSION, PATIENT_CONTEXT_VERSION or PLAN_VERSION;
# recording the new digest alone keeps every stored post result and paid answer current.
REVIEWED_GENERATION = 3
REVIEWED_HOLD_EPOCH = 4
REVIEWED = {
    # Generation 13: GENERATION is 3, because the entries below change what a page stores.
    # The generation-12 prompt and evidence branches are only for verifying a published scan's
    # embedded proof. Neither current extraction nor OCR opts into that reader.
    # A stored page that lost only descriptive attributes is current while its content reproduces;
    # a page that counts an item or evidence loss is not, as before.
    'attachment_extraction': '74d40a85bc3d6173259e81a8509b0274db7af92e084b39874c1580faa23cfb04',
    'attachment_feedback': 'ad9c9e4ca07834c0c8eff2e9ceb76e9fce15a2c2205a99a3ce8019b44a6b5f91',
    # Local admission and hold accounting only. Stored results and extraction rules are unchanged.
    # The operator's retry time also reaches the local checkpoints, to send a finished repair again.
    # A visit that only replays finished chunks leaves its slot to the next page.
    # A local answer waits for the run lock until the job's own deadline instead of being dropped.
    # What a page must satisfy to be stored, and what is stored, stay the same.
    # A fully rejected local pair can pause the page, without saving either answer.
    # The arrival lane changes only which waiting page is visited first.
    # A damaged scan cursor restarts the sweep. Page contents and held-post decisions do not change.
    # Removing the unused _CHECKPOINT_SCHEMA alias leaves checkpoint validation unchanged.
    'attachment_inference': '4adbcde9e90390392175dccb6e7d8298aecd6868c086123f2927e30f65322675',
    'clinical_allergies': 'ad15fad18f19e153f607066f3634cd46b32e3597b3e5bccb70c1bba37df7f29b',
    'clinical_care_detail': '54c015cc26708059b452425121dced189fdac6bfb528d977f8d0fa080cb70d3a',
    'clinical_chunking': '2cbb005ec370c38fdd633f29c63d04d5686447bf3994e59b4d860dfc9b5b8a02',
    # absolute_date now rejects a third day digit. The post/page validator already supplies only
    # complete dates with this same boundary (extract_field_validator), so its output is unchanged.
    'clinical_dates': '5face94e930bd8324e09669764cfea5ff88d8de150a60e1ea34bb577fb4226f9',
    'clinical_events': 'bf64390131c787281f364a742dc7687168baa3dc1a71cca6dce7036bde31e1ca',
    # Same-length escaped literals have a stable order. They still match the same names and values.
    # A comment no longer names a removed document; the code and stored results are unchanged.
    'clinical_labs': 'f31e3d018472fec56337a859d5531e60aafd06b7a3cced4af8125084fd1d673a',
    # Generation 13 applies the shared source and correction check to vital urgency.
    # Retained generation 12 evidence is still replayed under its original policy.
    'clinical_measurements': 'b9eee22b48d32c31539dd2b8c51466fe8563ab16d9cc8a5357ff3d2e60da1ceb',
    # Only readers check divided daily totals. The post/page validator is unchanged from v1.5.1.
    'clinical_medication_text': '9d9d15e408bc47d12c3afe348a4fc1b58ec3b1a8f5604a8e071961b7b7c11463',
    # Generation 13: questions, risks, past times, plans and the owners a sentence names are read into
    # the person and period of a claim, and a denial is bound to the finding or medicine it is told of.
    # A function whose absence is the finding (食欲なし) is read from the word on its own, not from
    # the tail of another finding's name (血尿, 副反応).
    # A numeric condition may start at the first digit after a named measurement.
    # Request and period validation share the same numeric threshold grammar.
    # A question or condition about taking a medicine is not a correction to an earlier report.
    # Only a report of use can stand on its own before a question, not an inventory count.
    # An explicit symptom or ongoing use can precede a separate proposal in the same sentence.
    'clinical_scope': '90869b75858d4ecc6e49ad4a743b835b78a843c9d0e945f45f115d6e56e84e62',
    'clinical_urgency': '5116a282235a29526c4c71e55d63f1c2091b38d581a263ede234983489986619',
    # Generation 13: the person of a page item can leave out a provider assignment or signature field.
    'clinical_values': '38ff37b10ffd859f21de22ffeff97968baa81b120c999f6a0a22b4e5546bb4d3',
    # The dictionary binding is built by one helper. Mentions and their stored binding are unchanged.
    'drug_mentions': 'c5e11b72e142464ef48a993393eb79f3559f6102a13657b4b659cec7f895dfef',
    'extract': 'f3fe32977e776aeabaea2e2283768ae9c415a6b32b612a4e520109c5f429791c',
    # Generation 13: subject, status and negation are checked under the generation-13 axes, and a
    # claim whose own wording does not settle them stays unconfirmed. A removed dose, frequency,
    # route, as-needed use or addressee is counted as a detail and no longer as an evidence drop.
    # A presence claimed where the next words deny the label stays unconfirmed whatever the label names.
    # A denial after 同薬は、 or before the repeated drug name may qualify use, never a dose or schedule.
    # An action may follow a threshold directly (38度以上で医師に連絡).
    # Keep the checked polarity and the end of a full dose/frequency statement for a later correction.
    'extract_evidence_checks': '84fcdcb97634dc0d6a10b53b61838f0b5ed51662b4e87b0c6ea798c067de2f6a',
    # Generation 13: a stop, wish or bar bound to a medicine leaves its use unconfirmed, and a request
    # reads its address line, also where that line ends its own sentence (薬剤師さんへ。).
    # A quoted medication denial is checked against the original predicate ending and owner.
    # A continued condition can span the quoted measurement and contact clauses.
    # Use the same denial check after a simple statement, a dose or a schedule.
    # The request recipient/sender unknown test reads request_vocabulary.UNKNOWN — the same string
    # literal as before — so validation output is unchanged.
    'extract_field_validator': '10b8bbe79ffb92d391d781ffd79d3172d65062b91853e5c9b953072d32e9ad9f',
    # Engine and extract_quality count validation issues even without repair. Stored results and holds agree.
    # Only the order of fully cached local OCR repairs changes. Original order still determines
    # the merged result. Completed pages, paid responses and the held-post path stay current.
    # A private failure marker distinguishes two rejected local answers from a missed call.
    # Generation 13: only an item or evidence loss demotes a replayed completeness record, and a
    # checkpoint read again keeps the detail count it already carried.
    'extract_llm_engine': 'f352ef8f5bdcfb3a6c73282f9493ac61bd787889cb34f7b6e5a0024520d29caf',
    # Generation 13: the prompt asks for the subject, status and negation of every medicine and symptom.
    # Initial and correction prompts require the measurement trigger and separate stock from use.
    # Ask for the whole condition in a request's quote. If only descriptive attributes are lost,
    # a stored result keeps its hint coverage.
    # FEWSHOT_SELECTION_VERSION was unused. Selection and the bound prompt text are identical.
    # The addressee token list is interpolated from the shared request vocabulary. The built prompt
    # head, published-v12 head and batch prompt are byte-identical (verified by hash comparison).
    'extract_llm_prompts': '800ea939db4c5a3de21d623fe2a0c5a04cd7c4cddbb5680f491152396700baa8',
    # Generation 13: a medicine name is also placed where a note writes its usage or action right after it.
    # A count of remaining stock or a wish does not establish current use.
    'extract_med_grounding': '7732c46c993f5ad1dfa65a6e0b1dfb978f0186438d18a82325f3375865ff729a',
    # Generation 13: drop_total adds the removed descriptive attributes, so the choice between a
    # first answer and its repair weighs the same removals as before.
    # Only a published scan replays its protection check with the generation-12 validator.
    'extract_quality': '69ce85b6db142135ec10098cbfffc9a26323c8b9f56a9c4c050b8ec12188aea1',
    'extract_request_cues': 'cfd6e1ecd2c3b382a421c0c225e19f47f95b7ae36e6555ce9b4ef0d1d310b2de',
    # Generation 13: check the address, preceding condition and action separately.
    # 念のため、 may precede the whole condition. It cannot stand in for a missing qualifier.
    # 体温が may precede 38.5℃以上なら, even outside the quote. Truncated numbers stay unverified.
    # A result-dependent request requires the earlier condition and the complete threshold.
    # The closing words of a request (お願いします) are no plan of the writer.
    'extract_request_grounding': 'b835cb73e5dfed2bda3eb70cca0c778d3df3f9997f52e5ef3e2b51635846997f',
    'extract_rx_actions': '4480f27bfe02f745fa87e2fdf1f99417202233da83ec2ce37e8fa261c33f9196',
    # Generation 13: status, subject and negated are required for medicines, status and subject for symptoms.
    'extract_schema': 'a6d03fb03b769a394ec5ca48bbd804522b756e1c2da52b110ae692a6bdfb4efb',
    # Generation 13: a result records its removed descriptive attributes under _details_dropped,
    # through its pieces and merged chunks; the key is absent while nothing was removed.
    'extract_validation': '647da6f385b7894731cff733544650e2f55e27e6a025cbee107b7d3751331e7e',
    'extract_validation_vocab': 'a77feed976d2f0c2417b81ab680afd07691372b4605c478ae54bcb5fc8c452fa',
    'extraction_medications': '7dc4e4ee48756d850523cf4f5adf6343a21db7a84624018c86f8c1be63eca62f',
    # Generation 13: LLM_EXTRACT_VERSION is 13. The currentness predicates are unchanged.
    'inference_version': '21b8e06d1e92866062dea715a9936eb8a232e272d92fbf65b6c8d5b151160c85',
    'intervention_schedule': '264bb5b3c8832e45a0922900320127eee7a855a203f002285d6fa862d5cc14d6',
    # The owner-aware declaration selects only already extracted detail keys. Legacy pharmacy rows,
    # their order, fingerprints and reference fields are byte-compatible, so no rerun or epoch rises.
    'patient_context': 'a01389538894c54900f95cf7476c2bfb909bff7a315b281b2d5224980ce2484c',
    # Generation 13: display may check a frozen reference against its retained generation 12.
    # Owner is added only outside the legacy pharmacy reference shape; legacy frames are unchanged.
    'patient_state_context': 'ffe08dd578400fff518f1216f5b81a639d6c99e00f1eb3baaf987b241830268b',
    'rules_message': 'c62d5d6ceed3ecdfa72ea4e255bd9b468bd970f08d4ef30090338a141a73bb53',
    'semantic_facts': '1479f4859b335c72d20e18e4b1da98bbd4f3e71346a0ed088b74d9fa763f4ffa',
    # semantic_facts now resolves the mandatory rubric from the occupations' lightweight
    # declarations (#2002): the pharmacy declaration reproduces every value byte-identically,
    # tests/semantic/test_semantic_rubric_declarations.py pins the equality, and the
    # meaning-contract and stored-result gates confirm the fingerprint does not move.
    # What a page stores and how a held post ends are unchanged.
    'semantic_quantities': '3c0c5ad5979619e1290342ebbffd2c601cbbd70cd85e57eabcca3b6e71042110',
}

# Definitions that shape the stored result but live in unbound sources, because the rest of their
# file is transport, storage or the path list: the request the local model receives (sampling,
# thinking, response format), the choice of that response format (the probe ladder and the
# downgrade order), the parse of its answer, the rule hints put into the prompt and the chunk size.
# An edit of one is classified like an edit of a bound source.
PINNED = {
    # An optional system part and history that no extraction request passes: the body each call
    # sends, the sampling the model runs with and the stored outputs are unchanged.
    # Pre-POST deferral and idle checks use the actual switch/slot. Page payload,
    # response parsing and stored fields are unchanged on both backends.
    # A request without a permit is timed in a marker file just before the POST: nothing sent or
    # stored changes.
    # Model/quota refusals stop retries and incomplete probes defer work. Successful requests,
    # response formats, parsing and stored fields are unchanged.
    ('local_llm', 'chat'): 'd392845f0cf186590003321125bda2b4b313f2ee5b41f4c2b0a0dca0b505fc31',
    ('local_llm', 'probe_format'): '72d5b803c6d6deaee03bbdc826b3db38df62283e0b430f4a1879fdd7219b28dd',
    ('extract_llm_provider', '_llm_call'): '43bfd8ec8694ccac22b284362420498c3a5f1583db3737d253daaaa690e6571e',
    # The synthetic evaluation can wait longer for the first answer. Every production caller keeps the
    # 10 s default, so the chosen format and the stored results are unchanged.
    ('extract_llm_provider', '_probe_format'): '91096a896d52dbfa471bd02c1c0d0be88d26b78f0e1e99e0023fd22f8554e76d',
    ('mcs_util', 'json_object'): '4adb5c167830fc880e6258eee24718160cfad87c9f9177148ac3765a15700a0e',
    ('mcs_util', '_model_object'): 'ee49abb5ac0f9c3ed58bbbee3e068b503c3a77b93861744a8bf35c2dd2719c81',
    ('mcs_util', 'strict_json'): '0caf97dafd2e1de42ab1ce14ac35edd2872a6fa5570d7f70b5f8a5a9eee4efd0',
    ('extract_llm_source_contract', '_rule_hints'): 'b54446d3f1d322a060e236f42c4918b83c58469a53b054ca5bfed82cd3ac3354',
}
PINNED_VALUES = {
    # The request-addressee vocabulary: prompt tokens are the stored extraction contract, variants are
    # the unambiguous spelling normalizations, target_words reproduce the legacy own-office matching.
    # An edit is output-affecting and must be classified like a bound-source edit (#843 for the
    # generation-affecting validator use).
    ('request_vocabulary', 'PROFESSIONS'): (
        request_vocabulary.Profession('医師', '医師', ('医師',), ('医師', '先生', 'クリニック')),
        request_vocabulary.Profession('看護師', '看護師', ('看護師', '訪問看護師', '訪問看護', 'ステーション'), ('看護師', '訪問看護', 'ステーション')),
        request_vocabulary.Profession('薬剤師', '薬剤師', ('薬剤師', '薬局', '調剤薬局', '調剤'), ('薬剤師', '薬局', '調剤')),
        request_vocabulary.Profession('ケアマネジャー', 'ケアマネ', ('ケアマネ', 'ケアマネジャー', 'ケアマネージャー'), ()),
        request_vocabulary.Profession('介護士', '介護士', ('介護士',), ()),
        request_vocabulary.Profession('家族', '家族', ('家族',), ()),
        request_vocabulary.Profession('本人', None, ('本人',), ()),
        request_vocabulary.Profession('その他', None, ('その他',), ()),
    ),
    ('request_vocabulary', 'UNKNOWN'): '不明',
    ('extract_llm_source_contract', '_CHUNK_SIZE'): 3000,
    ('extract_llm_provider', '_NEXT_FMT'): {'schema': 'object', 'object': 'plain'},
}


def _text_digest(module, name):
    source = inspect.getsource(getattr(importlib.import_module(module), name))
    return hashlib.sha256(source.encode('utf-8')).hexdigest()


def test_every_loaded_source_is_classified():
    loaded = set(extract_llm._LOADED_SOURCE_DIGESTS)
    assert not BOUND & UNBOUND
    assert loaded - BOUND - UNBOUND == set(), 'new loaded sources: place each in BOUND (OWN) or UNBOUND'
    assert (BOUND | UNBOUND) - loaded == set(), 'sources that are no longer loaded'


def test_every_edit_of_a_bound_source_is_classified():
    assert REVIEWED_GENERATION == attachment_extraction.GENERATION
    assert REVIEWED_HOLD_EPOCH == extract_llm_source_contract.HOLD_EPOCH
    assert set(REVIEWED) == BOUND
    changed = sorted(name for name in BOUND if extract_llm._LOADED_SOURCE_DIGESTS[name] != REVIEWED[name])
    assert not changed, (
        f'page extraction sources changed: {changed}. Raise attachment_extraction.GENERATION if the stored '
        'result changes, extract_llm_source_contract.HOLD_EPOCH if a held post can end differently, and '
        'one of the four versions if what a post stores changes; otherwise record the new digest for '
        'the current generation')


def test_every_edit_of_a_pinned_definition_is_classified():
    assert REVIEWED_GENERATION == attachment_extraction.GENERATION
    assert not {module for module, _ in (*PINNED, *PINNED_VALUES)} & BOUND
    changed = sorted(f'{module}.{name}' for (module, name), digest in PINNED.items()
                     if _text_digest(module, name) != digest)
    changed += sorted(f'{module}.{name}' for (module, name), value in PINNED_VALUES.items()
                      if getattr(importlib.import_module(module), name) != value)
    assert not changed, (
        f'page extraction definitions changed: {changed}. Raise attachment_extraction.GENERATION if the '
        'stored result changes, otherwise record the new text digest or value for the current generation')


def test_token_ignores_the_bytes_of_every_loaded_source(monkeypatch):
    token = attachment_extraction.contract()
    for name in extract_llm._LOADED_SOURCE_DIGESTS:
        monkeypatch.setitem(extract_llm._LOADED_SOURCE_DIGESTS, name, '0' * 64)
    assert attachment_extraction.contract() == token


@pytest.mark.parametrize('module,name,value', [
    (attachment_extraction, 'GENERATION', attachment_extraction.GENERATION + 1),
    (inference_version, 'CURRENT_VERSION', '9.9'),
    (extract_llm, 'EXTRACT_VERSION', extract_llm.EXTRACT_VERSION + 1),
    (extract_llm, 'PATIENT_CONTEXT_VERSION', extract_llm.PATIENT_CONTEXT_VERSION + 1),
])
def test_token_follows_the_generation_and_the_versions(monkeypatch, module, name, value):
    token = attachment_extraction.contract()
    monkeypatch.setattr(module, name, value)
    changed = attachment_extraction.contract()
    assert changed != token and len(changed) == len(token) == 64
