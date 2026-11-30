#!/usr/bin/env python3
"""Fetch finished experimental output and verify its exact runner and receipts."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def validate_gemma_execution(prepared, report, output):
    """Same runner bytes can select different model profiles through arguments."""
    if prepared.get('backend')!='gemma' or 'gemma_profile' not in prepared:return
    from curation.cloud.gemma_model_pilot import MODEL_PROFILES
    profile=prepared['gemma_profile']
    expected_model,expected_revision,_=MODEL_PROFILES[profile]
    if (report.get('model_profile')!=profile or report.get('model')!=expected_model
            or report.get('revision')!=expected_revision
            or report.get('thinking_probe') is not prepared.get('thinking_probe',False)):
        raise ValueError('Executed Gemma model identity or thinking profile differs')
    if 'extended_native_probe' in prepared and report.get('extended_native_probe') is not prepared['extended_native_probe']:
        raise ValueError('Executed native generation budget mode differs')
    if 'numerical_probe' in prepared and report.get('numerical_probe') is not prepared['numerical_probe']:
        raise ValueError('Executed numerical diagnostic mode differs')
    if prepared.get('thinking_probe') and report.get('state')=='TRIAL_COMPLETED':
        from scripts.evaluate_open_model_pilot import summarize_thinking_probe
        probe=json.loads((Path(output)/'thinking-comparison.json').read_text())
        if probe.get('model')!=expected_model or probe.get('revision')!=expected_revision:
            raise ValueError('Thinking comparison belongs to a different model')
        if prepared.get('extended_native_probe') and (probe.get('extended_native_probe') is not True
                or len(probe.get('pairs',[]))!=1
                or probe['pairs'][0].get('candidate',{}).get('fixture')!='LOGO_TONE'
                or probe.get('generation_settings')!={'max_new_tokens':3072,'max_time_seconds':600,
                    'do_sample':False,'num_beams':1,'use_cache':True}):
            raise ValueError('Extended native probe differs from its bounded control and budget')
        summarize_thinking_probe(probe)
        if prepared.get('numerical_probe'):
            if (probe.get('numerical_probe') is not True or len(probe['pairs'])!=1
                    or probe['pairs'][0]['candidate'].get('fixture')!='LOGO_TONE'
                    or probe['generation_settings']!={'max_new_tokens':1,'max_time_seconds':60,
                        'do_sample':False,'num_beams':1,'use_cache':True,'return_dict_in_generate':True,
                        'output_logits':True,'output_scores':True}):
                raise ValueError('Numerical probe differs from its bounded first-step configuration')
            for mode in probe['pairs'][0]['modes']:
                if mode['state']=='OPERATIONAL_FAILURE_RETRYABLE':continue
                if 'numerical_stages' in mode:
                    from curation.cloud.gemma_model_pilot import NumericalStageProbe
                    stages=mode['numerical_stages']
                    if (not isinstance(stages,list) or len(stages)!=len(NumericalStageProbe.stages)
                            or {row.get('stage') for row in stages}!=set(NumericalStageProbe.stages)):
                        raise ValueError('Numerical stage coverage differs from inspected topology')
                    for row in stages:
                        if (set(row)!={'stage','count','nonfinite_count','all_finite','dtype','device'}
                                or type(row['count']) is not int or not 0<row['count']<=1000000000
                                or type(row['nonfinite_count']) is not int
                                or not 0<=row['nonfinite_count']<=row['count']
                                or row['all_finite'] is not (row['nonfinite_count']==0)
                                or row['dtype']!='torch.float16' or row['device'] not in ('cuda:0','cuda:1')):
                            raise ValueError('Invalid scalar numerical stage evidence')
                for field in ('raw_logit_summary','processed_score_summary'):
                    summary=mode[field]
                    if (set(summary)!={'count','finite_count','nan_count','positive_infinity_count','negative_infinity_count','all_finite'}
                            or type(summary.get('count')) is not int or summary['count']!=262144
                            or any(type(summary.get(k)) is not int or summary[k]<0 for k in
                                ('finite_count','nan_count','positive_infinity_count','negative_infinity_count'))
                            or sum(summary[k] for k in ('finite_count','nan_count','positive_infinity_count','negative_infinity_count'))!=summary['count']
                            or summary.get('all_finite') is not (summary['finite_count']==summary['count'])
                            or mode.get('output_tokens')!=1 or 'report' in mode or 'response' in mode):
                        raise ValueError('Numerical diagnostic cannot become a content report')
                expected_state=('NUMERICAL_DIAGNOSTIC_FINITE_LOGITS_NOT_REPORT' if mode['raw_logit_summary']['all_finite']
                    else 'NUMERICAL_DIAGNOSTIC_NONFINITE_LOGITS_NOT_REPORT')
                if mode['state']!=expected_state:
                    raise ValueError('Numerical diagnostic state contradicts captured counts')
        if prepared.get('context_probe_sha256'):
            context=json.loads((Path(output)/'agentic-context-probe.json').read_text())
            if (context.get('input_artifact_sha256')!=prepared['context_probe_sha256']
                    or context.get('model')!=expected_model or context.get('revision')!=expected_revision
                    or context.get('approved_segments')!=0 or context.get('production_publish') is not False):
                raise ValueError('Context prefill belongs to a different request or model')
            if prepared.get('context_review_sha256'):
                if context.get('review_context_sha256')!=prepared['context_review_sha256']:
                    raise ValueError('Source-context decision identity differs')
                if context.get('state')=='VALIDATED_SOURCE_CONTEXT_DECISION_NOT_APPROVAL':
                    if (context.get('ended_with_eos') is not True
                            or type(context.get('actual_processor_input_tokens')) is not int
                            or not 0<context['actual_processor_input_tokens']<=32768
                            or type(context.get('actual_output_tokens')) is not int
                            or not 0<context['actual_output_tokens']<=1536
                            or context.get('generation_settings')!={'max_new_tokens':1536,'max_time':180,
                                'do_sample':False,'num_beams':1,'use_cache':True,'prefill_chunk_size':2048}):
                        raise ValueError('Source-context decision completion or generation settings differ')
                    from curation.cloud import agentic_video_controller as controller
                    bound=context['review_context']
                    if hashlib.sha256(json.dumps(bound,sort_keys=True,allow_nan=False).encode()).hexdigest()!=prepared['context_review_sha256']:
                        raise ValueError('Retained source-context evidence differs')
                    controller.validate_baseline_receipts(bound['source'],bound['completed_receipts'])
                    validation=controller.validate_decision(context['decision'],bound['source'],
                        bound['completed_receipts'],bound['remaining_budget'],bound['required_core_coverage'],
                        bound['required_audio_coverage'],audio_baseline_complete=not bound['baseline_context'].get('audio_unassessed_intervals'))
                    if validation!=context.get('validation'):
                        raise ValueError('Source-context validation differs from stored result')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--attempt', required=True)
    args = parser.parse_args()
    attempt = Path(args.attempt)
    dispatch = json.loads((attempt / 'dispatch-receipt.json').read_text())
    from kaggle.api.kaggle_api_extended import KaggleApi
    api = KaggleApi(); api.authenticate()
    state = str(api.kernels_status(dispatch['kernel']).status)
    print(state, flush=True)
    if not any(value in state.upper() for value in ('COMPLETE', 'ERROR', 'CANCEL')):
        return
    # Installed CLI ignores the /version suffix for outputs. Validate runner hash
    # rather than assuming the server honors a version-qualified download URL.
    paths, _ = api.kernels_output(dispatch['kernel'], str(attempt / 'output'))
    output = attempt / 'output/open-model-test'
    setup = json.loads((output / 'setup.json').read_text())
    notebook = json.loads((attempt / 'package/open-model-pilot.ipynb').read_text())
    source = next(cell['source'] for cell in notebook['cells'] if cell['cell_type'] == 'code')
    expected = re.search(r"status\('STARTING_MODEL_TEST', runner_sha256='([a-f0-9]{64})'", source).group(1)
    identity_path = output / 'runner-identity.json'
    if identity_path.exists():
        identity = json.loads(identity_path.read_text())
        if identity['sha256'] != expected:
            raise ValueError('Fetched output belongs to a different runner')
        preparation = attempt / 'package/preparation.json'
        if preparation.exists() and identity.get('helper_sha256') != json.loads(preparation.read_text()).get('helper_sha256'):
            raise ValueError('Fetched output belongs to a different helper')
        if preparation.exists():
            auxiliary = json.loads(preparation.read_text()).get('auxiliary_sha256', {})
            if auxiliary and identity.get('auxiliary_sha256') != auxiliary:
                raise ValueError('Fetched output belongs to a different nomination/resume package')
        binding = 'EXACT_RUNNER_HASH'
    elif (attempt / 'package/preparation.json').exists() and setup.get('state') != 'SETUP_OR_DEADLINE_FAILURE':
        raise ValueError('Missing executed runner identity')
    elif setup.get('runner_sha256') != expected and setup.get('state') != 'SETUP_OR_DEADLINE_FAILURE':
        # Older wrappers dropped runner_sha256 at final status. Verify via earlier
        # evidence only for those historical runs and label the weaker binding.
        binding = 'WRAPPER_DROPPED_FINAL_RUNNER_HASH'
    else:
        binding = 'EXACT_RUNNER_HASH' if setup.get('runner_sha256') == expected else 'SETUP_FAILED_BEFORE_RUNNER'
    receipt = json.loads((output / 'output-receipt.json').read_text())
    actual = {path.name for path in output.iterdir() if path.is_file() and path.name != 'output-receipt.json'}
    if actual != set(receipt):
        raise ValueError('Output file set differs from receipt')
    valid = {name: (output / name).is_file() and hashlib.sha256((output / name).read_bytes()).hexdigest() == sha
        for name, sha in receipt.items()}
    if not all(valid.values()):
        raise ValueError('Output receipt mismatch')
    report = json.loads((output / 'status.json').read_text()) if (output / 'status.json').exists() else setup
    preparation_path = attempt / 'package/preparation.json'
    if preparation_path.exists():
        prepared = json.loads(preparation_path.read_text())
        if (output/'status.json').exists():validate_gemma_execution(prepared,report,output)
        if prepared.get('source_plan_sha256') and report.get('source_plan_sha256') != prepared['source_plan_sha256']:
            raise ValueError('Executed creator discovery inventory differs from prepared trial')
        if prepared.get('external_resume_input'):
            expected_input=prepared['external_resume_input'];actual_input=json.loads((output/'checkpoint-input-receipt.json').read_text())
            if (actual_input.get('sha256')!=expected_input['sha256'] or actual_input.get('dataset')!=expected_input['remote_id']
                    or str(actual_input.get('version'))!=str(expected_input['version'])
                    or actual_input.get('exact_bytes_verified') is not True
                    or actual_input.get('metadata_files')!=len(expected_input['member_sha256'])
                    or actual_input.get('approved_segments')!=0 or actual_input.get('production_publish') is not False):
                raise ValueError('Executed private checkpoint input differs from exact receipt')
        if prepared.get('backend')=='refine' and (output/'dense-reinspection-manifest.json').exists():
            from curation.cloud import dense_reinspection, nomination_review, open_model_pilot
            dense_reinspection.verify_output(output,prepared,open_model_pilot,nomination_review)
        if (output / 'status.json').exists() and prepared.get('backend') in {'gemma','qwen'} and prepared.get('request_contract') is not None:
            if report.get('request_contract') != prepared['request_contract']:
                raise ValueError('Executed request contract differs from prepared trial')
            if report.get('verification_subset') != prepared.get('verification_subset'):
                raise ValueError('Executed case profile differs from prepared trial')
            if report.get('repair_probe', False) != prepared.get('repair_probe', False):
                raise ValueError('Executed repair profile differs from prepared trial')
            if prepared.get('candidate_plan_sha256') and report.get('candidate_plan_sha256') != prepared['candidate_plan_sha256']:
                raise ValueError('Executed nomination plan differs')
            if prepared.get('backend') == 'qwen' and (report.get('profile') != prepared['qwen_profile']
                    or report.get('model_audio_supplied') is not False):
                raise ValueError('Executed Qwen profile or audio scope differs')
            if prepared.get('backend')=='qwen' and report.get('processing_mode','images')!=prepared.get('qwen_processing_mode','images'):
                raise ValueError('Executed Qwen processing mode differs')
    results = []; model_records=[]
    from curation.cloud import evidence_records, open_model_pilot
    for path in output.glob('*.json'):
        record = json.loads(path.read_text())
        if evidence_records.is_model_record(path.name, record, open_model_pilot):
            model_records.append(record)
            if record.get('request_identity',{}).get('model')=='Qwen/Qwen3-VL-8B-Instruct':
                from curation.cloud import qwen_evidence
                qwen_evidence.validate(record,prepared,(output/'runtime.json').read_bytes())
            results.append({'file': path.name, 'state': record['state'], 'synthetic': record['synthetic'],
                'inference_seconds': record.get('inference_seconds'), 'diagnostic': record.get('diagnostic')})
    qwen_accounting=None
    if preparation_path.exists() and prepared.get('backend')=='qwen':
        from curation.cloud import qwen_evidence
        manifest_path=output/'candidate-manifest.json'
        runtime_path=output/'runtime.json'
        qwen_accounting=qwen_evidence.verify_trial(
            json.loads(manifest_path.read_text()) if manifest_path.exists() else None,
            model_records,report,prepared,runtime_path.read_bytes() if runtime_path.exists() else b'',open_model_pilot)
    q = api.quota_view(); gpu = q.gpu_quota
    quota = {'used_hours': gpu.time_used.total_seconds() / 3600,
        'reserved_hours': gpu.time_reserved.total_seconds() / 3600 if gpu.time_reserved else 0,
        'allowed_hours': gpu.total_time_allowed.total_seconds() / 3600,
        'pay_to_scale': gpu.is_pay_to_scale_enabled, 'checked_at': time.time()}
    (attempt / 'quota-after.json').write_text(json.dumps(quota, indent=2))
    result = {'version': dispatch['versionNumber'], 'state': state, 'status': report,
        'wrapper_status': setup, 'execution_finished_normally': setup.get('state') == 'CLOUD_PROCESS_FINISHED'
            and report.get('state') == 'TRIAL_COMPLETED',
        'output_receipt_valid': True, 'runner_binding': binding, 'candidate_results': results,
        'qwen_case_accounting':qwen_accounting,
        'quota': quota, 'downloaded_files': len(paths)}
    (attempt / 'result-verification.json').write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
