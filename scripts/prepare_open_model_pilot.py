#!/usr/bin/env python3
"""Prepare the authorized existing-notebook GPU trial; no execution on import."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import sys
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SLUG = 'naveeneppalapally/aerialviews-cpu-library-inspection'
PACKAGES = ['torch==2.2.1', 'torchaudio==2.2.1', 'torchvision==0.17.1',
    'numpy==1.26.4', 'transformers==4.51.0', 'tokenizers==0.21.4',
    'accelerate==1.6.0', 'optimum==1.27.0', 'auto-gptq==0.7.1', 'peft==0.15.2',
    'huggingface-hub==0.35.3', 'sentencepiece==0.2.1', 'pillow==11.3.0',
    'librosa==0.11.0', 'yt-dlp==2026.8.19',
    'pyarrow==19.0.1', 'datasets==3.5.0', 'pandas==2.2.3',
    'scipy==1.15.2', 'numba==0.61.2', 'llvmlite==0.44.0',
    'yt-dlp-ejs==0.8.0', 'deno==2.9.5', 'lm-format-enforcer==0.11.3']
GEMMA_PACKAGES = ['torch==2.8.0', 'torchaudio==2.8.0', 'torchvision==0.23.0',
    'numpy==1.26.4', 'transformers==5.10.1', 'tokenizers==0.22.2',
    'accelerate==1.10.1', 'huggingface-hub==1.5.0', 'sentencepiece==0.2.1',
    'pillow==11.3.0', 'librosa==0.11.0', 'scipy==1.15.2',
    'numba==0.61.2', 'llvmlite==0.44.0', 'lm-format-enforcer==0.11.3',
    'yt-dlp==2026.8.19', 'yt-dlp-ejs==0.8.0', 'deno==2.9.5']
CPU_PACKAGES = ['yt-dlp==2026.8.19', 'yt-dlp-ejs==0.8.0', 'deno==2.9.5']
QWEN_PACKAGES = ['torch==2.8.0', 'torchvision==0.23.0', 'numpy==1.26.4',
    'transformers==5.10.1', 'tokenizers==0.22.2', 'accelerate==1.10.1',
    'huggingface-hub==1.5.0', 'pillow==11.3.0', 'lm-format-enforcer==0.11.3', *CPU_PACKAGES]
TRANSITION_PACKAGES = ['scenedetect==0.6.7.1', 'opencv-python-headless==4.11.0.86']
REFINEMENT_PACKAGES = [*CPU_PACKAGES, 'numpy==1.26.4', *TRANSITION_PACKAGES]


def prepare(output, dependency_cache=None, backend='minicpm', contract='focused', verification_subset=False,
        candidate_plan=None, resume_output=None, child_seconds=1800, repair_probe=False, refinement_plan=None,
        transition_control=False, stream_checkpoints=False, resume_input_receipt=None, audio_clock_probe=False,
        source_failure_output=None, transnet_probe=False, motion_control=False, qwen_processing_mode='images', source_plan=None,
        qwen_whole_source_plan=None, qwen_source_output=None, agentic_review=False,
        agentic_resume_state=None, gemini_youtube_reference=False, thinking_probe=False, gemma_profile='e4b',context_probe=None,context_review=None,extended_native_probe=False,numerical_probe=False):
    output = Path(output)
    if (output.parent / 'dispatch-receipt.json').exists():
        raise ValueError('A dispatched attempt is immutable; prepare a new attempt directory')
    if backend not in {'minicpm', 'gemma', 'cpu', 'qwen', 'refine'}:
        raise ValueError('Unknown reviewed runtime')
    if gemma_profile not in {'e4b','12b-unified'} or gemma_profile!='e4b' and (backend!='gemma' or not thinking_probe):
        raise ValueError('Unified challenger requires isolated Gemma thinking experiment')
    if context_probe and not thinking_probe:raise ValueError('Context prefill requires isolated thinking experiment')
    if context_review and not context_probe:raise ValueError('Context decision requires its measured text artifact')
    if type(extended_native_probe) is not bool or extended_native_probe and (not thinking_probe
            or gemma_profile!='12b-unified' or backend!='gemma' or context_probe):
        raise ValueError('Extended native probe requires one isolated 12B control pair')
    if type(numerical_probe) is not bool or numerical_probe and (not thinking_probe
            or gemma_profile!='12b-unified' or backend!='gemma' or context_probe or extended_native_probe):
        raise ValueError('Numerical probe requires isolated 12B first-step diagnostics')
    if thinking_probe and (backend != 'gemma' or contract != 'thematic' or candidate_plan
            or agentic_review or verification_subset or repair_probe or resume_output):
        raise ValueError('Thinking probe requires isolated Gemma thematic matched pairs')
    if source_plan and backend != 'cpu':
        raise ValueError('Creator discovery inventory requires the CPU screening backend')
    if contract not in {'focused', 'thematic', 'temporal', 'temporal-v2'} or backend not in {'gemma','qwen'} and contract != 'focused':
        raise ValueError('Thematic challenger requires the reviewed Gemma runner')
    if backend == 'qwen' and (contract != 'temporal-v2' or verification_subset or candidate_plan or resume_output or repair_probe):
        raise ValueError('Qwen requires its isolated eight-case visual-only temporal-v2 profile')
    if bool(qwen_whole_source_plan)!=bool(qwen_source_output):
        raise ValueError('Whole-source Qwen requires both its plan and verified CPU source output')
    if agentic_review and (backend!='gemma' or contract!='temporal-v2' or not candidate_plan
            or verification_subset or not stream_checkpoints):
        raise ValueError('Agentic Gemma review requires a full temporal-v2 plan with durable checkpoints')
    if gemini_youtube_reference and (not agentic_review or backend!='gemma' or not candidate_plan
            or not stream_checkpoints):
        raise ValueError('Gemini YouTube reference requires bounded agentic Gemma source review')
    if agentic_resume_state and not agentic_review:
        raise ValueError('Agentic resume state requires agentic review mode')
    if qwen_whole_source_plan and (backend!='qwen' or qwen_processing_mode!='native-video'):
        raise ValueError('Whole-source visual inspection requires native-video Qwen')
    if backend == 'refine' and (not refinement_plan or candidate_plan or verification_subset or repair_probe):
        raise ValueError('Dense CPU refinement requires its isolated receipt-bound plan')
    if refinement_plan and backend != 'refine': raise ValueError('Refinement plan requires CPU refinement backend')
    if transition_control and backend!='refine':raise ValueError('Transition control requires isolated CPU refinement')
    if audio_clock_probe and backend!='refine':raise ValueError('Audio clock diagnostic requires isolated CPU refinement')
    if source_failure_output and backend not in {'qwen','refine'}:raise ValueError('Source access history requires an inspected cloud comparison')
    if qwen_processing_mode not in {'images','native-video'} or qwen_processing_mode!='images' and backend!='qwen':
        raise ValueError('Native video mode requires the isolated Qwen comparison')
    if transnet_probe and backend!='refine':raise ValueError('TransNet experiment requires isolated remote CPU refinement')
    if motion_control and backend!='refine':raise ValueError('Motion control requires isolated CPU refinement')
    if stream_checkpoints and not (backend=='refine' or backend=='gemma' and (candidate_plan or thinking_probe)
            or backend=='qwen' and qwen_whole_source_plan):
        raise ValueError('Checkpoint streaming requires a finite source inspection plan')
    if resume_input_receipt and (not resume_output or backend not in {'gemma','refine','cpu'}):
        raise ValueError('External resume input requires actual finite inspection output')
    runner_args = ['--contract', contract] if backend in {'gemma','qwen'} else []
    if thinking_probe: runner_args.append('--thinking-probe')
    if extended_native_probe:runner_args.append('--extended-native-probe')
    if numerical_probe:runner_args.append('--numerical-probe')
    if backend=='gemma':runner_args.extend(['--model-profile',gemma_profile])
    if type(child_seconds) is not int or not 1800 <= child_seconds <= 6300:
        raise ValueError('Reviewed child budget must be 1800-6300 seconds')
    if child_seconds != 1800 and not (candidate_plan or backend == 'qwen' and qwen_whole_source_plan):
        raise ValueError('Extended budget requires a finite source review plan')
    auxiliary = {}
    context_probe_sha256=None
    context_review_sha256=None
    if context_probe:
        from curation.cloud.gemma_model_pilot import validate_context_probe_messages
        data=Path(context_probe).read_bytes()
        validate_context_probe_messages(json.loads(data))
        auxiliary['whole-source-context-probe.json']=data
        context_probe_sha256=hashlib.sha256(data).hexdigest()
        runner_args+=['--context-probe','whole-source-context-probe.json']
        if context_review:
            from curation.cloud import agentic_gemma_adapter,agentic_video_controller,gemma_model_pilot
            review_data=Path(context_review).read_bytes();review_context=json.loads(review_data)
            gemma_model_pilot.validate_context_review_messages(review_context,json.loads(data),
                agentic_gemma_adapter,agentic_video_controller)
            auxiliary['whole-source-context-review.json']=review_data
            for name in ('agentic_gemma_adapter.py','agentic_video_controller.py'):
                auxiliary[name]=(ROOT/'curation/cloud'/name).read_bytes()
            context_review_sha256=hashlib.sha256(json.dumps(review_context,sort_keys=True,allow_nan=False).encode()).hexdigest()
            runner_args+=['--context-review','whole-source-context-review.json']
    if stream_checkpoints:
        auxiliary['checkpoint_stream.py']=(ROOT/'curation/cloud/checkpoint_stream.py').read_bytes()
    if backend in {'gemma','qwen','refine'}:
        auxiliary['source_session.py'] = (ROOT / 'curation/cloud/source_session.py').read_bytes()
    if backend in {'cpu','refine'}:
        auxiliary['nomination_review.py'] = (ROOT / 'curation/cloud/nomination_review.py').read_bytes()
    source_plan_sha = None
    if source_plan:
        from curation.cloud.source_screen_pilot import validate_source_plan
        inventory = validate_source_plan(json.loads(Path(source_plan).read_text()))
        data = json.dumps(inventory, sort_keys=True, allow_nan=False).encode()
        source_plan_sha = hashlib.sha256(data).hexdigest()
        auxiliary['creator-source-plan.json'] = data
        runner_args += ['--source-plan', 'creator-source-plan.json']
    if backend == 'refine':
        from curation.cloud import dense_reinspection
        auxiliary['source_admission.py']=(ROOT/'curation/cloud/source_admission.py').read_bytes()
        refinement = dense_reinspection.validate_plan(json.loads(Path(refinement_plan).read_text()))
        if not refinement['tasks']: raise ValueError('No native contexts to dispatch; other audit gates remain pending')
        auxiliary['transition_probe.py'] = (ROOT / 'curation/cloud/transition_probe.py').read_bytes()
        auxiliary['dense-reinspection-plan.json'] = json.dumps(refinement,sort_keys=True,allow_nan=False).encode()
        runner_args += ['--plan','dense-reinspection-plan.json']
        if transition_control:runner_args.append('--transition-control')
        if audio_clock_probe:
            if refinement.get('audio_probe_window') not in dense_reinspection.windows(refinement):
                raise ValueError('Audio probe must reference an exact receipt-bound inspection window')
            auxiliary['audio_clock_probe.py']=(ROOT/'curation/cloud/audio_clock_probe.py').read_bytes()
            runner_args.append('--audio-clock-probe')
        if transnet_probe:
            auxiliary['transnet_probe.py']=(ROOT/'curation/cloud/transnet_probe.py').read_bytes()
            runner_args.append('--transnet-probe')
        if motion_control:runner_args.append('--motion-control')
        if source_failure_output:
            from curation.cloud import nomination_review as source_review, source_admission
            receipt=source_review.verified_output(source_failure_output)
            state=json.loads((Path(source_failure_output)/'source-transport-state.json').read_text())
            history=source_admission.validate({'policy':source_admission.POLICY,
                'origin_receipt_sha256':source_review.digest(receipt),'sources':state['sources']})
            auxiliary['source-admission-history.json']=json.dumps(history,sort_keys=True,allow_nan=False).encode()
            runner_args+=['--source-admission-history','source-admission-history.json']
    if backend == 'qwen':
        auxiliary['gemma_model_pilot.py'] = (ROOT / 'curation/cloud/gemma_model_pilot.py').read_bytes()
        auxiliary['source_admission.py']=(ROOT/'curation/cloud/source_admission.py').read_bytes()
        if qwen_processing_mode=='native-video':
            auxiliary['qwen_native_video_contract.py']=(ROOT/'curation/cloud/qwen_native_video_contract.py').read_bytes()
            runner_args+=['--processing-mode','native-video']
        qwen_whole_source_sha=None
        if qwen_whole_source_plan:
            from curation.cloud import nomination_review as review
            supplied=review.validate_plan(json.loads(Path(qwen_whole_source_plan).read_text()))
            derived=review.make_source_plan(qwen_source_output,supplied['videoId'])
            if derived!=supplied:
                raise ValueError('Whole-source plan is not identical to the verified CPU receipt output')
            plan_bytes=json.dumps(supplied,sort_keys=True,allow_nan=False).encode()
            auxiliary['qwen-whole-source-plan.json']=plan_bytes
            auxiliary['nomination_review.py']=(ROOT/'curation/cloud/nomination_review.py').read_bytes()
            auxiliary['qwen_source_plan.py']=(ROOT/'curation/cloud/qwen_source_plan.py').read_bytes()
            runner_args+=['--whole-source-plan','qwen-whole-source-plan.json']
            qwen_whole_source_sha=hashlib.sha256(plan_bytes).hexdigest()
            if stream_checkpoints:
                auxiliary['checkpoint_stream.py']=(ROOT/'curation/cloud/checkpoint_stream.py').read_bytes()
        if source_failure_output:
            from curation.cloud import nomination_review as source_review,qwen_visual_pilot
            receipt=source_review.verified_output(source_failure_output)
            state=json.loads((Path(source_failure_output)/'source-transport-state.json').read_text())
            history=qwen_visual_pilot.validate_admission_history({'policy':'RECEIPT_BOUND_SOURCE_ACCESS_COOLDOWN_V1',
                'origin_receipt_sha256':source_review.digest(receipt),'sources':state['sources']})
            auxiliary['source-admission-history.json']=json.dumps(history,sort_keys=True,allow_nan=False).encode()
            runner_args+=['--source-admission-history','source-admission-history.json']
    if agentic_review:
        for filename in ('agentic_video_controller.py','agentic_gemma_adapter.py','agentic_review_runtime.py',
                'youtube_transcripts.py'):
            auxiliary[filename]=(ROOT/'curation/cloud'/filename).read_bytes()
        runner_args.append('--agentic-review')
        if agentic_resume_state:
            if (agentic_resume_state != 'resume/agentic-review-state.json'
                    or not resume_output or not resume_input_receipt):
                raise ValueError('Agentic resume requires the exact state bundled in a verified private Dataset input')
            runner_args += ['--agentic-resume-state',agentic_resume_state]
    if gemini_youtube_reference:
        auxiliary['gemini_youtube_reference.py']=(ROOT/'curation/cloud/gemini_youtube_reference.py').read_bytes()
    if repair_probe:
        if backend != 'gemma' or contract != 'temporal-v2' or verification_subset or candidate_plan or resume_output:
            raise ValueError('Repair probe requires the isolated versioned Gemma profile')
        auxiliary['transition_probe.py'] = (ROOT / 'curation/cloud/transition_probe.py').read_bytes()
        runner_args.append('--repair-probe')
    if candidate_plan:
        from curation.cloud import nomination_review as review
        from curation.cloud import evidence_records, open_model_pilot as shared
        if backend != 'gemma' or contract not in {'temporal', 'temporal-v2'} or verification_subset:
            raise ValueError('Nomination review requires the dual-head Gemma profile')
        plan = review.validate_plan(json.loads(Path(candidate_plan).read_text()))
        if agentic_review and plan.get('version')!=2:
            raise ValueError('Agentic review requires a full-source version-2 plan')
        if gemini_youtube_reference and plan.get('version')!=2:
            raise ValueError('Gemini reference comparison requires a full-source version-2 plan')
        auxiliary['candidate-review-plan.json'] = json.dumps(plan, sort_keys=True, allow_nan=False).encode()
        auxiliary['nomination_review.py'] = (ROOT / 'curation/cloud/nomination_review.py').read_bytes()
        runner_args += ['--candidate-plan', 'candidate-review-plan.json', '--admission-seconds', str(child_seconds-600)]
        if resume_output:
            source_receipt=review.verified_output(resume_output)
            wanted = {c['candidate_id'] for c in review.tasks(plan)}
            # Preserve receipt order rather than filesystem enumeration, so
            # normalized evidence bytes match an independently stored bundle.
            for name in source_receipt:
                if not name.endswith('.json'):continue
                path=Path(resume_output)/name
                value = json.loads(path.read_text())
                if evidence_records.is_model_record(path.name, value, shared) and value['candidate']['candidate_id'] in wanted:
                    auxiliary['resume/' + path.name] = path.read_bytes()
            receipt = {name.removeprefix('resume/'): hashlib.sha256(data).hexdigest()
                for name, data in auxiliary.items() if name.startswith('resume/')}
            auxiliary['resume/output-receipt.json'] = json.dumps(receipt).encode()
            runner_args += ['--resume-output', 'resume']
    elif resume_output:
        if backend not in {'cpu','refine'}: raise ValueError('Resume requires an exact nomination review plan')
        from curation.cloud import nomination_review as review
        receipt = review.verified_output(resume_output)
        for name in receipt:
            if not name.endswith('.json'): continue  # Verified logs are not manifests.
            value = json.loads((Path(resume_output) / name).read_text())
            if isinstance(value, dict) and 'window' in value and (backend!='refine' or value.get('record_type')=='DENSE_REINSPECTION_WINDOW'):
                auxiliary['resume/' + name] = (Path(resume_output) / name).read_bytes()
            elif backend=='refine' and name=='source-transport-state.json':
                # A different pending window must not reset source admission
                # failures or cooldowns when the package normalizes a receipt.
                auxiliary['resume/' + name] = (Path(resume_output) / name).read_bytes()
        if not any(name.startswith('resume/') and name!='resume/source-transport-state.json' for name in auxiliary):
            raise ValueError('No source records to resume')
        receipt = {name.removeprefix('resume/'): hashlib.sha256(data).hexdigest()
            for name, data in auxiliary.items() if name.startswith('resume/')}
        auxiliary['resume/output-receipt.json'] = json.dumps(receipt).encode()
        runner_args += ['--resume-output', 'resume']
    if agentic_resume_state:
        # The state is sourced from a checksum-verified prior output and then
        # bundled as an immutable private Dataset input. A bare /kaggle/input
        # string in notebook metadata is not evidence that the Dataset is attached.
        from curation.cloud import resume_inputs
        receipt=review.verified_output(resume_output)
        state_path=Path(resume_output)/'agentic-review-state.json'
        if receipt.get(state_path.name)!=hashlib.sha256(state_path.read_bytes()).hexdigest():
            raise ValueError('Agentic resume state is absent from the verified output receipt')
        state=json.loads(state_path.read_text());resume_inputs.safe_metadata(state)
        auxiliary['resume/agentic-review-state.json']=state_path.read_bytes()
        files={name:data for name,data in auxiliary.items() if name.startswith('resume/')}
        files.pop('resume/output-receipt.json',None)
        state_receipt={name.removeprefix('resume/'):hashlib.sha256(data).hexdigest() for name,data in files.items()}
        files['resume/output-receipt.json']=json.dumps(state_receipt).encode()
        auxiliary['resume/output-receipt.json']=files['resume/output-receipt.json']
    if verification_subset:
        if backend != 'gemma' or contract not in {'thematic', 'temporal'}:
            raise ValueError('Verification requires the thematic/temporal Gemma runner')
        runner_args.append('--verification-subset')
    external_resume=None
    if resume_input_receipt:
        from curation.cloud import resume_inputs
        files={name:data for name,data in auxiliary.items() if name.startswith('resume/')}
        external_resume=resume_inputs.validate_remote_input(json.loads(Path(resume_input_receipt).read_text()),files)
        auxiliary['resume_inputs.py']=(ROOT/'curation/cloud/resume_inputs.py').read_bytes()
        auxiliary['checkpoint_stream.py']=(ROOT/'curation/cloud/checkpoint_stream.py').read_bytes()
    packages = {'minicpm': PACKAGES, 'gemma': GEMMA_PACKAGES, 'cpu': CPU_PACKAGES, 'qwen': QWEN_PACKAGES,
        'refine': REFINEMENT_PACKAGES}[backend]
    if repair_probe: packages = [*packages, *TRANSITION_PACKAGES]
    if transnet_probe:packages=[*packages,'tensorflow-cpu==2.19.1']
    output = Path(output); output.mkdir(parents=True, exist_ok=True)
    # Metadata only: weights, CUDA libraries and model packages load on Kaggle.
    dependencies = json.loads(Path(dependency_cache).read_text()) if dependency_cache else {}
    for package in ['uv==0.8.22', *packages]:
        if package in dependencies:
            continue
        name, version = package.split('==')
        with urllib.request.urlopen(f'https://pypi.org/pypi/{name}/{version}/json', timeout=30) as response:
            record = json.load(response)
        wheels = [{k: entry[k] for k in ('filename', 'url', 'digests', 'size')} for entry in record['urls'] if entry['filename'].endswith('.whl')]
        if not wheels:
            raise ValueError('Binary distribution required: ' + name)
        dependencies[package] = {'license': record['info'].get('license'),
            'license_expression': record['info'].get('license_expression'), 'wheels': wheels}
    (output / 'dependency-artifacts.json').write_text(json.dumps(
        {package: dependencies[package] for package in ['uv==0.8.22', *packages]}, indent=2))
    source = (ROOT / {'minicpm': 'curation/cloud/open_model_pilot.py',
        'gemma': 'curation/cloud/gemma_model_pilot.py', 'cpu': 'curation/cloud/source_screen_pilot.py',
        'qwen': 'curation/cloud/qwen_visual_pilot.py', 'refine': 'curation/cloud/dense_reinspection.py'}[backend]).read_bytes()
    helper = (ROOT / 'curation/cloud/open_model_pilot.py').read_bytes() if backend in {'gemma', 'cpu', 'qwen','refine'} else b''
    helper_encoded = base64.b64encode(helper).decode()
    helper_sha = hashlib.sha256(helper).hexdigest()
    encoded = base64.b64encode(source).decode()
    sha = hashlib.sha256(source).hexdigest()
    embedded_auxiliary={name:data for name,data in auxiliary.items()
        if not external_resume or not name.startswith('resume/')}
    checkpoint_binding=None;checkpoint_artifacts=[]
    if stream_checkpoints:
        from curation.cloud import checkpoint_stream
        checkpoint_artifacts=['runtime.json','runner-identity.json']
        if backend=='gemma':
            if thinking_probe:
                checkpoint_artifacts+=[f'thinking-pair-{index:02d}.json' for index in range(1 if extended_native_probe or numerical_probe else 4)]
                if context_probe:checkpoint_artifacts.append('agentic-context-probe.json')
            else:
                checkpoint_artifacts+=['candidate-manifest.json']+[c['candidate_id']+'.json' for c in review.tasks(plan)]
            if agentic_review:checkpoint_artifacts+=['agentic-review-state.json','agentic-review.json']
            if gemini_youtube_reference:checkpoint_artifacts.append('gemini-youtube-reference.json')
        elif backend=='qwen':
            from curation.cloud import qwen_source_plan
            checkpoint_artifacts+=['candidate-manifest.json','source-transport-state.json']+[
                c['candidate_id']+'.json' for c in qwen_source_plan.candidates(supplied,review)]
        else:
            checkpoint_artifacts+=['dense-reinspection-manifest.json','source-transport-state.json']+[
                w['candidate_id']+'.json' for w in dense_reinspection.windows(refinement)]
            if audio_clock_probe:checkpoint_artifacts.append('audio-clock-probe.json')
        checkpoint_binding=hashlib.sha256(checkpoint_stream.canonical({'nonce':uuid.uuid4().hex,
            'runner_sha256':sha,'helper_sha256':helper_sha,'artifacts':sorted(checkpoint_artifacts),
            'auxiliary_sha256':{name:hashlib.sha256(data).hexdigest() for name,data in auxiliary.items()}})).hexdigest()
    (output / 'preparation.json').write_text(json.dumps({'runner_sha256': sha,
        'helper_sha256': helper_sha if helper else None, 'backend': backend,
        'request_contract': contract if backend in {'gemma','qwen'} else None,
        'qwen_profile': (('QWEN_NATIVE_VIDEO_WHOLE_SOURCE_1FPS_VISUAL_ONLY_NOT_AUDIO_NOT_APPROVAL_V1'
            if qwen_whole_source_plan else 'QWEN_MATCHED_NATIVE_VIDEO_V1_EIGHT_CASES_NOT_AUDIO_OR_FULL_SOURCE') if qwen_processing_mode=='native-video'
            else 'QWEN_MATCHED_VISUAL_V1_EIGHT_CASES_NOT_AUDIO_OR_FULL_SOURCE') if backend == 'qwen' else None,
        'qwen_whole_source_plan_sha256': qwen_whole_source_sha if backend=='qwen' else None,
        'qwen_processing_mode':qwen_processing_mode if backend=='qwen' else None,
        'source_plan_sha256': source_plan_sha,
        'verification_subset': verification_subset,
        'repair_probe': repair_probe,
        'transition_control': transition_control,
        'audio_clock_probe': audio_clock_probe,
        'transnet_probe': transnet_probe,
        'motion_control': motion_control,
        'agentic_review':agentic_review,
        'gemini_youtube_reference':gemini_youtube_reference,
        'thinking_probe':thinking_probe,
        'extended_native_probe':extended_native_probe,
        'numerical_probe':numerical_probe,
        'context_probe_sha256':context_probe_sha256,
        'context_review_sha256':context_review_sha256,
        'gemma_profile':gemma_profile if backend=='gemma' else None,
        'checkpoint_stream_binding':checkpoint_binding,'checkpoint_stream_artifacts':sorted(checkpoint_artifacts),
        'external_resume_input':external_resume,
        'refinement_plan_sha256': dense_reinspection.digest(refinement) if backend=='refine' else None,
        'candidate_plan_sha256': review.digest(plan) if candidate_plan else None,
        'auxiliary_sha256': {name: hashlib.sha256(data).hexdigest() for name, data in auxiliary.items()},
        'child_seconds': child_seconds, 'max_seconds': child_seconds+900,
        'model_runtime_packages': packages, 'production_publish': False}, indent=2))
    gemini_reference_code=''
    if gemini_youtube_reference:
        video_id=plan['videoId']; title=plan['source_metadata'].get('title','')
        duration_ms=plan['source_metadata']['duration_ms']
        gemini_reference_code=(
            "        sys.path.insert(0, str(root))\n"
            "        from gemini_youtube_reference import run_reference\n"
            "        def reference_checkpoint(report):\n"
            "            status('GEMINI_REFERENCE_CHECKPOINT', reference_state=report.get('state'),\n"
            "                interaction_id=report.get('interaction_id'), poll_count=report.get('poll_count', 0))\n"
            "            flush_checkpoints()\n"
            f"        reference_report=run_reference({video_id!r}, {title!r}, {duration_ms!r},\n"
            "            output/'gemini-youtube-reference.json', on_checkpoint=reference_checkpoint)\n"
            "        status('GEMINI_REFERENCE_RECORDED', gemini_requests=int(bool(reference_report.get('interaction_id'))),\n"
            "            reference_state=reference_report.get('state'), interaction_id=reference_report.get('interaction_id'))\n"
            "        flush_checkpoints()\n")
    code = f'''import base64, hashlib, json, os, signal, subprocess, sys, tempfile, time, shutil, threading, collections
from pathlib import Path
output = Path('/kaggle/working/open-model-test'); output.mkdir(exist_ok=True)
started = time.monotonic()
checkpoint_bridge = None
def flush_checkpoints():
    if checkpoint_bridge is None: return
    try:
        for line in checkpoint_bridge.snapshot(): print(line, flush=True)
    except Exception as error:
        print(json.dumps({{'state':'CHECKPOINT_STREAM_FAILED_PENDING_RECOVERY', 'error_class':type(error).__name__}}),flush=True)
def status(state, **extra):
    data = {{'state': state, 'production_publish': False, 'approved_segments': 0,
        'gemini_requests': 0, 'elapsed_seconds': time.monotonic() - started, **extra}}
    temp = output/'setup.tmp'; temp.write_text(json.dumps(data, indent=2)); temp.replace(output/'setup.json')
    print(json.dumps({{'state': state, 'elapsed_seconds': data['elapsed_seconds']}}), flush=True)
env = dict(os.environ)
for name in list(env):
    if any(part in name.upper() for part in ('TOKEN', 'SECRET', 'API_KEY', 'KAGGLE_KEY', 'GEMINI', 'GOOGLE_APPLICATION_CREDENTIALS')):
        env.pop(name, None)
env.update(OMP_NUM_THREADS='2', OPENBLAS_NUM_THREADS='2', MKL_NUM_THREADS='2',
    HF_HUB_DISABLE_TELEMETRY='1', HF_HUB_DISABLE_IMPLICIT_TOKEN='1', HF_HUB_DOWNLOAD_TIMEOUT='120',
    HF_HUB_DISABLE_PROGRESS_BARS='1', TOKENIZERS_PARALLELISM='false', PIP_DISABLE_PIP_VERSION_CHECK='1')
def command(args, timeout, record=False):
    process = subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    captured = collections.deque(maxlen=512)
    def read_output():
        for line in iter(process.stdout.readline, b''):
            captured.append(line[-4000:])
            if record and line.startswith(b'{{"state":'):
                print(line.decode(errors='replace').strip(), flush=True)
                flush_checkpoints()
    reader = threading.Thread(target=read_output, daemon=True); reader.start()
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL); process.wait(); reader.join(timeout=5)
        raise TimeoutError('Bounded child deadline')
    reader.join(timeout=5); data = b''.join(captured)
    if record:
        import re
        log = re.sub(r'https?://\\S+', '<URL>', data.decode(errors='replace')[-24000:])
        (output/'runner-log.txt').write_text(log)
    if process.returncode:
        # Setup has no source URLs or secrets; retain a bounded diagnostic with URL redaction.
        import re
        tail = re.sub(r'https?://\\S+', '<URL>', data.decode(errors='replace')[-4000:])
        (output/'setup-diagnostic.json').write_text(json.dumps({{'returncode': process.returncode, 'tail': tail}}))
        raise RuntimeError('SETUP_OR_RUN_PROCESS_FAILED')
try:
    status('SETTING_UP_ISOLATED_CLOUD_ENVIRONMENT')
    with tempfile.TemporaryDirectory(prefix='av-open-model-', dir='/tmp') as root:
        root = Path(root)
        if {bool(external_resume)!r}:
            # Restore metadata from a private versioned input before dependency
            # installation or loading GPU weights. Never fetch with worker credentials.
            import importlib.util
            for name in ('checkpoint_stream.py','resume_inputs.py'):
                data=base64.b64decode({ {name:base64.b64encode(embedded_auxiliary[name]).decode() for name in ('checkpoint_stream.py','resume_inputs.py') if name in embedded_auxiliary}!r}[name])
                if hashlib.sha256(data).hexdigest()!={ {name:hashlib.sha256(embedded_auxiliary[name]).hexdigest() for name in ('checkpoint_stream.py','resume_inputs.py') if name in embedded_auxiliary}!r}[name]:raise ValueError('Checkpoint adapter checksum differs')
                (root/name).write_bytes(data)
            sys.path.insert(0,str(root))
            spec=importlib.util.spec_from_file_location('resume_inputs',root/'resume_inputs.py')
            input_module=importlib.util.module_from_spec(spec);spec.loader.exec_module(input_module)
            receipt={external_resume!r}
            matches=list(Path('/kaggle/input').rglob(receipt['filename']))
            if len(matches)!=1:raise ValueError('Exact mounted checkpoint input required')
            input_module.restore_bundle(matches[0],root,receipt['member_sha256'],receipt['sha256'])
            (output/'checkpoint-input-receipt.json').write_text(json.dumps({{'sha256':receipt['sha256'],
                'dataset':receipt['remote_id'],'version':receipt['version'],'metadata_files':len(receipt['member_sha256']),
                'exact_bytes_verified':True,'approved_segments':0,'production_publish':False}}))
            status('CHECKPOINT_INPUT_VERIFIED_BEFORE_MODEL_SETUP')
        # A wheel-only installer; never compile quantization or FlashAttention.
        command([sys.executable, '-m', 'pip', 'install', '--only-binary=:all:', '--no-deps',
            '--target', str(root/'uv'), 'uv==0.8.22'], 120)
        uv = root/'uv/bin/uv'
        env['UV_PYTHON_INSTALL_DIR'] = str(root/'python')
        command([str(uv), 'venv', '--python', '3.11.13', str(root/'venv')], 180)
        python = root/'venv/bin/python'
        env['PATH'] = str(python.parent) + os.pathsep + env.get('PATH', '')
        command([str(uv), 'pip', 'install', '--python', str(python), '--only-binary=:all:',
            *{packages!r}], 600)
        freeze = subprocess.run([str(uv), 'pip', 'freeze', '--python', str(python)], env=env,
            capture_output=True, timeout=30, check=True)
        (output/'installed-packages.txt').write_bytes(freeze.stdout)
        source = base64.b64decode({encoded!r})
        if hashlib.sha256(source).hexdigest() != {sha!r}: raise ValueError('Runner checksum differs')
        runner = root/'cloud_runner.py'; runner.write_bytes(source)
        helper = base64.b64decode({helper_encoded!r})
        if helper:
            if hashlib.sha256(helper).hexdigest() != {helper_sha!r}: raise ValueError('Helper checksum differs')
            (root/'open_model_pilot.py').write_bytes(helper)
        (output/'runner-identity.json').write_text(json.dumps({{'sha256': hashlib.sha256(runner.read_bytes()).hexdigest(),
            'helper_sha256': hashlib.sha256(helper).hexdigest() if helper else None,
            'auxiliary_sha256': { {name: hashlib.sha256(data).hexdigest() for name,data in auxiliary.items()}!r} }}))
        for name, encoded_aux in { {name: base64.b64encode(data).decode() for name,data in embedded_auxiliary.items()}!r}.items():
            target = root/name; target.parent.mkdir(parents=True, exist_ok=True)
            data = base64.b64decode(encoded_aux)
            if hashlib.sha256(data).hexdigest() != { {name: hashlib.sha256(data).hexdigest() for name,data in auxiliary.items()}!r}[name]:
                raise ValueError('Auxiliary checksum differs')
            target.write_bytes(data)
        if {stream_checkpoints!r}:
            import importlib.util
            spec=importlib.util.spec_from_file_location('checkpoint_stream',root/'checkpoint_stream.py')
            bridge_module=importlib.util.module_from_spec(spec); spec.loader.exec_module(bridge_module)
            checkpoint_bridge=bridge_module.Emitter(output,{checkpoint_binding!r},{sorted(checkpoint_artifacts)!r})
            flush_checkpoints()
        status('STARTING_MODEL_TEST', runner_sha256={sha!r})
        runner_args = [str(root/value) if value in {tuple(auxiliary)!r} or value == 'resume' or value.startswith('resume/') else value for value in {runner_args!r}]
        command([str(python), str(runner), '--output', str(output), *runner_args], {child_seconds!r}, record=True)
{gemini_reference_code}        
        status('CLOUD_PROCESS_FINISHED')
except Exception as error:
    status('SETUP_OR_DEADLINE_FAILURE', error_class=type(error).__name__)
finally:
    flush_checkpoints()
    shutil.rmtree('/tmp/aerialviews-model-cache', ignore_errors=True)
    receipts = {{p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in output.iterdir() if p.is_file() and p.name != 'output-receipt.json'}}
    (output/'output-receipt.json').write_text(json.dumps(receipts, indent=2))
'''
    compile(code, 'cloud-pilot', 'exec')
    notebook = {'nbformat': 4, 'nbformat_minor': 5, 'metadata': {'kernelspec': {'display_name': 'Python 3', 'language': 'python', 'name': 'python3'}},
        'cells': [{'cell_type': 'markdown', 'metadata': {}, 'id': 'purpose', 'source':
            '# AerialViews: bounded cloud media test\n\nExisting private notebook. '
            + ('Includes one public-YouTube Gemini reference request when the existing notebook secret is available. '
                if gemini_youtube_reference else 'No Gemini key required. ')
            + f'Reviewed runtime: {backend}. '
            + ('Finite CPU native-frame source screening with full work plans and explicit unexamined ranges. '
                if backend == 'cpu' else 'Finite CPU detector comparison on receipt-bound transition contexts. '
                if backend=='refine' else 'Bounded T4 experiment with controlled fixtures and sampled real-media windows. ')
            + 'Media is decoded transiently into memory. '
            'No saved raw videos/frames, published approvals or production catalog writes. '
            'Model fit and short-window output are feasibility measurements, not a pristine-footage accuracy benchmark. '
            f'The prior CPU notebook version remains in version history. Run capped at {int((child_seconds+900)/60)} minutes. '\
            'Completed private Kaggle outputs carry checksum receipts; abrupt termination recovery is not proven.\n'},
            {'cell_type': 'code', 'metadata': {}, 'id': 'bounded-trial', 'execution_count': None, 'outputs': [], 'source': code}]}
    serialized=json.dumps(notebook,indent=2)
    if len(serialized.encode())>900000:
        raise ValueError('Notebook exceeds local 900 KB submission budget; use a private checkpoint input for resume data')
    (output / 'open-model-pilot.ipynb').write_text(serialized)
    metadata = {'id': SLUG, 'id_no': 137965617, 'title': 'AerialViews CPU Library Inspection',
        'code_file': 'open-model-pilot.ipynb', 'language': 'python', 'kernel_type': 'notebook',
        'is_private': True, 'enable_gpu': backend not in {'cpu','refine'}, 'enable_tpu': False, 'enable_internet': True,
        'dataset_sources': [external_resume['remote_id']+'/'+str(external_resume['version'])] if external_resume else [],
        'competition_sources': [], 'kernel_sources': [], 'model_sources': []}
    (output / 'kernel-metadata.json').write_text(json.dumps(metadata, indent=2))
    return {'kernel': SLUG, 'runner_sha256': sha, 'prepared': str(output), 'dispatched': False}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__); parser.add_argument('--output', required=True)
    parser.add_argument('--dependency-cache')
    parser.add_argument('--backend', choices=['minicpm', 'gemma', 'cpu', 'qwen','refine'], default='minicpm')
    parser.add_argument('--contract', choices=['focused', 'thematic', 'temporal', 'temporal-v2'], default='focused')
    parser.add_argument('--repair-probe', action='store_true')
    parser.add_argument('--verification-subset', action='store_true')
    parser.add_argument('--candidate-plan')
    parser.add_argument('--refinement-plan')
    parser.add_argument('--transition-control',action='store_true')
    parser.add_argument('--audio-clock-probe',action='store_true')
    parser.add_argument('--source-failure-output')
    parser.add_argument('--transnet-probe',action='store_true')
    parser.add_argument('--motion-control',action='store_true')
    parser.add_argument('--qwen-processing-mode',choices=['images','native-video'],default='images')
    parser.add_argument('--source-plan')
    parser.add_argument('--qwen-whole-source-plan')
    parser.add_argument('--qwen-source-output')
    parser.add_argument('--agentic-review',action='store_true')
    parser.add_argument('--agentic-resume-state')
    parser.add_argument('--gemini-youtube-reference',action='store_true')
    parser.add_argument('--thinking-probe',action='store_true')
    parser.add_argument('--context-probe')
    parser.add_argument('--context-review')
    parser.add_argument('--extended-native-probe',action='store_true')
    parser.add_argument('--numerical-probe',action='store_true')
    parser.add_argument('--gemma-profile',choices=['e4b','12b-unified'],default='e4b')
    parser.add_argument('--stream-checkpoints',action='store_true')
    parser.add_argument('--resume-input-receipt')
    parser.add_argument('--resume-output')
    parser.add_argument('--child-seconds', type=int, default=1800)
    args = parser.parse_args()
    print(json.dumps(prepare(args.output, args.dependency_cache, args.backend, args.contract, args.verification_subset,
        args.candidate_plan, args.resume_output, args.child_seconds, args.repair_probe,args.refinement_plan,args.transition_control,args.stream_checkpoints,args.resume_input_receipt,args.audio_clock_probe,args.source_failure_output,args.transnet_probe,args.motion_control,args.qwen_processing_mode,args.source_plan,args.qwen_whole_source_plan,args.qwen_source_output,args.agentic_review,args.agentic_resume_state,args.gemini_youtube_reference,args.thinking_probe,args.gemma_profile,args.context_probe,args.context_review,args.extended_native_probe,args.numerical_probe)))
