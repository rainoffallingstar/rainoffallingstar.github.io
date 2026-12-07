import argparse
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import games_colab as pipeline
import games_gpu_worker as worker


class TierTests(unittest.TestCase):
    def test_tiers_cover_every_colab_gpu(self):
        self.assertEqual(set(pipeline.GPU_TIERS), {'T4', 'L4', 'G4', 'A100', 'H100'})
        self.assertEqual({profile['gpu'] for profile in pipeline.GPU_TIERS.values()},
                         {'T4', 'L4', 'G4', 'A100', 'H100'})

    def test_cpu_tier_is_the_last_resort(self):
        self.assertEqual(pipeline.TIERS['CPU']['device'], 'cpu')
        self.assertEqual(pipeline.degrade_chain('CPU'), ['CPU'])

    def test_degrade_chain_steps_down_but_skips_cpu_by_default(self):
        self.assertEqual(pipeline.degrade_chain('A100'), ['A100', 'L4', 'T4'])
        self.assertEqual(pipeline.degrade_chain('T4'), ['T4'])
        self.assertEqual(pipeline.degrade_chain('H100'),
                         ['H100', 'G4', 'A100', 'L4', 'T4'])
        self.assertEqual(pipeline.degrade_chain('A100', allow_cpu=True),
                         ['A100', 'L4', 'T4', 'CPU'])

    def test_cpu_tier_caps_visits(self):
        self.assertEqual(pipeline.TIERS['CPU']['visits'], 200)
        self.assertEqual(pipeline.TIERS['T4']['visits'], 1000)
        args = pipeline.profile_args(argparse.Namespace(visits=None), {}, 'CPU')
        self.assertEqual(args.visits, 200)
        override = pipeline.profile_args(argparse.Namespace(visits=None), {'visits': 500}, 'CPU')
        self.assertEqual(override.visits, 500)

    def test_checkpoint_key_ignores_threads_and_batch(self):
        q = {'id': '8', 'moves': [['B', 'D4']], 'analyzeTurns': [0, 1],
             'maxVisits': 1000, 'overrideSettings': {'reportAnalysisWinratesAs': 'BLACK'}}
        artifacts = {'engine': {'name': 'kata', 'sha256': 'a' * 64},
                     'network': {'name': 'net', 'sha256': 'b' * 64}}
        fast = pipeline.checkpoint_key('s', q, artifacts)
        same = pipeline.checkpoint_key('s', q, artifacts)
        self.assertEqual(fast, same)
        slower = {**q, 'maxVisits': 500}
        self.assertNotEqual(fast, pipeline.checkpoint_key('s', slower, artifacts))
        other_engine = {'engine': {'name': 'kata-cpu', 'sha256': 'c' * 64},
                        'network': {'name': 'net', 'sha256': 'b' * 64}}
        self.assertNotEqual(fast, pipeline.checkpoint_key('s', q, other_engine))
        self.assertNotEqual(fast, pipeline.checkpoint_key('other', q, artifacts))

    def test_cpu_config_omits_cuda_keys(self):
        args = argparse.Namespace(visits=1000, positions=2, search_threads=1, nn_batch=4)
        text = pipeline.config_text(args, 'cpu')
        self.assertNotIn('cuda', text.lower())
        self.assertIn('maxVisits = 1000', text)
        self.assertIn('numAnalysisThreads = 2', text)
        self.assertIn('cudaUseFP16', pipeline.config_text(args, 'gpu'))

    def test_cpu_engine_falls_back_to_eigen_build(self):
        def fake(url):
            if url == pipeline.RELEASES:
                return {'tag_name': 'v1.18.2', 'draft': False, 'prerelease': False,
                        'assets': [], 'published_at': '2026-08-30T00:00:00Z'}
            return [
                {'tag_name': 'v1.18.2', 'draft': False, 'prerelease': False,
                 'published_at': '2026-08-30T00:00:00Z',
                 'assets': [{'name': 'katago-v1.18.2-cuda12.8-cudnn9.8.0-linux-x64.zip',
                             'browser_download_url': 'https://x/y.zip', 'size': 1,
                             'digest': 'sha256:' + 'a' * 64}]},
                {'tag_name': 'v1.18.1', 'draft': False, 'prerelease': False,
                 'published_at': '2026-08-01T00:00:00Z',
                 'assets': [{'name': 'katago-v1.18.1-eigenavx2-linux-x64.zip',
                             'browser_download_url': ('https://github.com/lightvector/KataGo/releases/'
                                                      'download/v1.18.1/katago-v1.18.1-eigenavx2-linux-x64.zip'),
                             'size': 123, 'digest': 'sha256:' + 'b' * 64}]},
            ]
        with patch.object(pipeline, 'fetch_json', side_effect=fake):
            engine = pipeline.resolve_engine('cpu')
        self.assertEqual(engine['name'], 'katago-v1.18.1-eigenavx2-linux-x64.zip')

    def test_allocation_failure_detection(self):
        self.assertTrue(pipeline.is_allocation_failure('Allocation refused (precondition failed)'))
        self.assertTrue(pipeline.is_allocation_failure('Backend returned HTTP 503'))
        self.assertTrue(pipeline.is_allocation_failure('TooManyAssignments'))
        self.assertFalse(pipeline.is_allocation_failure('KataGo exited 1'))

    def test_github_token_read_from_environment(self):
        with patch.dict(worker.os.environ, {'GITHUB_PAT': 'secret-token'}, clear=False):
            self.assertEqual(worker.github_token(), 'secret-token')
        with patch.dict(worker.os.environ, {'GITHUB_PAT': '', 'GH_TOKEN': 'gh-token'}, clear=False):
            self.assertEqual(worker.github_token(), 'gh-token')
        with patch.dict(worker.os.environ, {'GITHUB_PAT': '', 'GH_TOKEN': ''}, clear=False):
            self.assertIsNone(worker.github_token())

    def test_api_header_uses_token_only_for_github_api(self):
        captured = {}
        def fake_urlopen(request, timeout):
            captured['auth'] = request.get_header('Authorization')
            return object()
        with patch.object(worker.urllib.request, 'urlopen', side_effect=fake_urlopen), \
                patch.dict(worker.os.environ, {'GITHUB_PAT': 'secret-token'}, clear=False):
            worker.open_url('https://api.github.com/repos/x/y')
            self.assertEqual(captured['auth'], 'Bearer secret-token')
            worker.open_url('https://media.katagotraining.org/x')
            self.assertIsNone(captured['auth'])
        with patch.object(worker.urllib.request, 'urlopen', side_effect=fake_urlopen), \
                patch.dict(worker.os.environ, {'GITHUB_PAT': '', 'GH_TOKEN': ''}, clear=False):
            worker.open_url('https://api.github.com/x')
            self.assertIsNone(captured['auth'])

    def test_t4_preset_matches_the_measured_anchor(self):
        profile = pipeline.GPU_TIERS['T4']
        self.assertEqual((profile['positions'], profile['nn_batch'], profile['search_threads']),
                         (32, 32, 1))

    def test_larger_cards_get_more_concurrent_positions(self):
        order = ['T4', 'L4', 'A100', 'G4', 'H100']
        values = [pipeline.GPU_TIERS[name]['positions'] for name in order]
        self.assertEqual(values, sorted(values))
        self.assertGreater(pipeline.GPU_TIERS['H100']['positions'], pipeline.GPU_TIERS['T4']['positions'])

    def test_profile_resolves_by_gpu_and_rejects_conflicts(self):
        self.assertEqual(pipeline.resolve_profile(None, 'A100')['gpu'], 'A100')
        self.assertEqual(pipeline.resolve_profile(None, None)['gpu'], 'T4')
        with self.assertRaises(ValueError):
            pipeline.resolve_profile('T4', 'A100')
        with self.assertRaises(ValueError):
            pipeline.resolve_profile('V100', None)

    def test_explicit_values_override_tier_defaults(self):
        base = argparse.Namespace(visits=1000)
        explicit = {'positions': 64}
        args = pipeline.profile_args(base, explicit, 'T4')
        self.assertEqual(args.gpu, 'T4')
        self.assertEqual(args.positions, 64)
        self.assertEqual(args.nn_batch, 32)
        self.assertEqual(args.max_games, 2)
        cpu = pipeline.profile_args(base, explicit, 'CPU')
        self.assertEqual(cpu.device, 'cpu')
        self.assertEqual(cpu.nn_batch, 0)
class SessionGuardTests(unittest.TestCase):
    def test_parse_sessions_reads_hardware_and_name(self):
        text = ('[katago-games-abc] ep1 | Hardware: T4 | Shape: Standard | Variant: GPU\n'
                '[other] ep2 | Hardware: CPU | Shape: High-RAM | Variant: DEFAULT | Status: idle\n')
        table = pipeline.parse_sessions(text)
        self.assertEqual(table['ep1']['name'], 'katago-games-abc')
        self.assertEqual(table['ep1']['hardware'], 'T4')
        self.assertEqual(table['ep2']['hardware'], 'CPU')
        self.assertEqual(table['ep2']['status'], 'idle')

    def test_gpu_session_must_match_the_requested_accelerator(self):
        table = {'ep1': {'name': 'run', 'hardware': 'T4'}}
        self.assertEqual(pipeline.require_gpu_session(table, 'run', 'T4'), 'ep1')
        with self.assertRaises(ValueError):
            pipeline.require_gpu_session({'ep1': {'name': 'run', 'hardware': 'CPU'}}, 'run', 'T4')
        with self.assertRaises(ValueError):
            pipeline.require_gpu_session({}, 'run', 'T4')

    def test_clean_server_refuses_leftover_assignments(self):
        pipeline.require_clean_server({})
        with self.assertRaises(ValueError):
            pipeline.require_clean_server({'ep1': {'name': 'leftover', 'hardware': 'CPU'}})

    def test_reclaim_stops_unnamed_gpu_leaks_only(self):
        table = {'leak': {'name': '?', 'hardware': 'T4'},
                 'named': {'name': 'other-run', 'hardware': 'T4'},
                 'cpu': {'name': '?', 'hardware': 'CPU'}}
        with patch.object(pipeline.subprocess, 'run') as command, patch('builtins.print'):
            reaped = pipeline.reclaim_unnamed(['colab'], table)
        self.assertEqual(reaped, ['leak'])
        self.assertEqual([call.args[0] for call in command.call_args_list],
                         [['colab', 'stop', '--session', 'leak']])

    def test_reclaim_is_a_noop_without_leaks(self):
        table = {'named': {'name': 'other-run', 'hardware': 'L4'}}
        with patch.object(pipeline.subprocess, 'run') as command:
            self.assertEqual(pipeline.reclaim_unnamed(['colab'], table), [])
        command.assert_not_called()

    def test_session_listing_retries_a_transient_disconnect(self):
        class Result:
            def __init__(self, returncode, stdout, stderr=''):
                self.returncode, self.stdout, self.stderr = returncode, stdout, stderr
        blip = Result(1, '', 'RemoteDisconnected: connection reset')
        good = Result(0, '[run] ep1 | Hardware: T4 | Shape: Standard | Variant: GPU\n')
        with patch.object(pipeline.subprocess, 'run', side_effect=[blip, good]) as command, \
             patch.object(pipeline.time, 'sleep'):
            table = pipeline.session_listing(['colab'])
        self.assertEqual(table['ep1']['hardware'], 'T4')
        self.assertEqual(command.call_count, 2)

    def test_session_listing_gives_up_after_repeated_blips(self):
        class Result:
            returncode, stdout, stderr = 1, '', 'connection reset'

        def fail(*args, **kwargs):
            return Result()

        with patch.object(pipeline.subprocess, 'run', side_effect=fail) as command, \
             patch.object(pipeline.time, 'sleep'):
            with self.assertRaises(ValueError):
                pipeline.session_listing(['colab'])
        self.assertGreaterEqual(command.call_count, 2)


class PipelineTests(unittest.TestCase):
    def test_latest_orders_by_created_at_not_rating(self):
        def net(name, date, elo):
            return {
                'name': name, 'created_at': date, 'log_gamma': elo,
                'run': 'https://katagotraining.org/api/runs/kata1/?format=json',
                'is_random': False,
                'model_file': f'https://media.katagotraining.org/uploaded/networks/models/kata1/{name}.bin.gz',
                'model_file_sha256': 'c' * 64, 'model_file_bytes': 123,
            }
        old = net('kata1-old', '2026-03-01T00:00:00Z', 95)
        fresh = net('kata1-new', '2026-03-02T00:00:00Z', 85)
        with patch.object(pipeline, 'fetch_json', return_value={'results': [old, fresh], 'next': None}):
            self.assertEqual(pipeline.resolve_network()['name'], 'kata1-new')

    def test_missing_turns_keep_original_history_and_order(self):
        query = {'id': '8', 'moves': [['B', 'D4'], ['W', 'Q16']], 'analyzeTurns': [0, 1, 2]}
        remaining = pipeline.incomplete_queries([query], {('8', 1)})
        self.assertEqual(remaining, [{**query, 'analyzeTurns': [0, 2]}])
        self.assertEqual(query['analyzeTurns'], [0, 1, 2])

    def test_results_require_final_matching_positions(self):
        response = {
            'id': '8', 'turnNumber': 2, 'isDuringSearch': False,
            'rootInfo': {'visits': 1000, 'winrate': 0.6, 'scoreLead': 3.2},
            'moveInfos': [],
        }
        self.assertEqual(pipeline.result_key(response, {('8', 2)}), ('8', 2))
        for bad in ({**response, 'isDuringSearch': True}, {**response, 'turnNumber': True},
                    {**response, 'turnNumber': 3}, {**response, 'error': 'illegal'}):
            with self.assertRaises(ValueError):
                pipeline.result_key(bad, {('8', 2)})

    def test_index_preserves_unrelated_changes_and_requires_same_sgf(self):
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp)
            index = data / 'index.json'
            sgf = data / '8.sgf'
            sgf.write_bytes(b'(;GM[1])')
            item = {'id': 8, 'review': '8.json', 'sgf': '8.sgf', 'status': 'pending'}
            other = {'id': 9, 'review': '9.json', 'sgf': '9.sgf', 'status': 'ready', 'latestEdit': 1}
            index.write_text(json.dumps({'schemaVersion': 1, 'games': [item, other]}))
            review = b'{"schemaVersion":1,"moves":[],"positions":[{}]}\n'
            stored = b'{"schemaVersion":2,"moves":[],"positions":[{}]}\n'
            with self.assertRaises(ValueError):
                pipeline.publish(index, item, 'bad', review)
            self.assertFalse((data / '8.json').exists())
            pipeline.publish(index, item, worker.file_sha256(sgf), review)
            self.assertEqual((data / '8.json').read_bytes(), stored)
            items = json.loads(index.read_bytes())['games']
            self.assertEqual(items, [{**item, 'status': 'ready'}, other])

    def test_pending_replay_replacement_requires_identical_replay(self):
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp)
            item = {'id': 8, 'review': '8.json', 'sgf': '8.sgf', 'status': 'pending'}
            index, sgf, destination = data / 'index.json', data / '8.sgf', data / '8.json'
            sgf.write_bytes(b'(;GM[1])')
            item['sgfSha256'] = worker.file_sha256(sgf)
            index.write_bytes(pipeline.json_bytes({'schemaVersion': 1, 'games': [item]}))
            replay = {'schemaVersion': 2, 'size': 19, 'moves': [], 'positions': None}
            destination.write_bytes(pipeline.json_bytes(replay))
            with self.assertRaises(ValueError):
                pipeline.publish(index, item, item['sgfSha256'],
                                 pipeline.json_bytes({**replay, 'moves': ['changed'], 'positions': [{}]}))
            self.assertEqual(json.loads(destination.read_bytes()), replay)
            with self.assertRaises(ValueError):
                pipeline.publish(index, item, item['sgfSha256'], pipeline.json_bytes(replay),)
            complete = pipeline.json_bytes({**replay, 'positions': [{}], 'provenance': {}})
            pipeline.publish(index, item, item['sgfSha256'], complete)
            self.assertEqual(json.loads(destination.read_bytes()), json.loads(complete))
            self.assertEqual(json.loads(index.read_bytes())['games'][0]['status'], 'ready')

    def test_cleanup_retries_only_the_known_endpoint(self):
        cli = ['colab', '--config', '/tmp/isolated-state']
        unrelated = {'unrelated': {'name': 'other', 'hardware': 'T4'}}
        active = {**unrelated, 'owned': {'name': 'this-run', 'hardware': 'T4'}}
        with patch.object(pipeline, 'session_listing', side_effect=[active, active, unrelated]), \
             patch.object(pipeline.subprocess, 'run') as command, patch('builtins.print'):
            pipeline.release(cli, 'this-run', 'owned', unrelated)
        self.assertEqual([call.args[0] for call in command.call_args_list],
                         [[*cli, 'stop', '--session', 'owned']] * 2)

    def test_extracts_only_an_unambiguous_allocation_post(self):
        base = 'https://colab.research.google.com/tun/m/assign?nbh='
        one = 'ba549478_ee9a_4401_a0a5_94e282666fde........'
        two = 'ba549478_ee9a_4401_a0a5_94e282666fdf........'
        first = f'Request: POST {base}{one}&variant=GPU&accelerator=T4'
        self.assertEqual(pipeline.allocation_id(f'Request: GET {base}{two}\n{first}\n{first}'),
                         'ba549478-ee9a-4401-a0a5-94e282666fde')
        self.assertIsNone(pipeline.allocation_id(f'{first}\nRequest: POST {base}{two}'))

    def test_release_reaps_new_unnamed_leak_instead_of_aborting(self):
        leaked = {'leak': {'name': '?', 'hardware': 'T4'}}
        with patch.object(pipeline, 'session_listing', side_effect=[leaked, {}]), \
             patch.object(pipeline.subprocess, 'run') as command, patch('builtins.print'):
            pipeline.release(['colab'], 'this-run', None, {})
        self.assertEqual([call.args[0] for call in command.call_args_list],
                         [['colab', 'stop', '--session', 'leak']])

    def test_release_refuses_new_named_session(self):
        with patch.object(pipeline, 'session_listing', return_value={'new': {'name': 'foreign', 'hardware': 'T4'}}), \
             patch.object(pipeline.subprocess, 'run') as command:
            with self.assertRaises(ValueError):
                pipeline.release(['colab'], 'this-run', None, {})
        command.assert_not_called()

    def test_reap_stops_late_orphan_but_not_foreign_hardware(self):
        before = {'kept': {'name': '?', 'hardware': 'T4'}}
        after = {**before,
                 'leak': {'name': '?', 'hardware': 'L4'},
                 'other': {'name': 'someone', 'hardware': 'L4'}}
        with patch.object(pipeline, 'session_listing', return_value=after), \
             patch.object(pipeline.subprocess, 'run') as command, patch('builtins.print'):
            pipeline.reap_orphan(['colab'], 'leak-free', {'L4'}, before)
        self.assertEqual([call.args[0] for call in command.call_args_list],
                         [['colab', 'stop', '--session', 'leak']])

    def test_sweep_targets_only_tried_gpu_tiers(self):
        after = {'leak': {'name': '?', 'hardware': 'L4'},
                 't4': {'name': '?', 'hardware': 'T4'}}
        with patch.object(pipeline, 'session_listing', return_value=after), \
             patch.object(pipeline.subprocess, 'run') as command, patch('builtins.print'):
            pipeline.sweep_orphans(['A100', 'L4'], {})
        self.assertEqual([call.args[0] for call in command.call_args_list],
                         [['colab', 'stop', '--session', 'leak']])
        command.reset_mock()
        with patch.object(pipeline, 'session_listing', return_value=after), \
             patch.object(pipeline.subprocess, 'run') as command, patch('builtins.print'):
            pipeline.sweep_orphans(['CPU'], {})
        command.assert_not_called()

    def test_bad_digest_cannot_install_artifact(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(worker, 'open_url') as download:
            import io
            download.return_value = io.BytesIO(b'release')
            path = Path(temp) / 'kata.zip'
            with self.assertRaises(ValueError):
                worker.download_verified({'url': 'https://example.test/a', 'sha256': 'a' * 64, 'size': 7}, path)
            self.assertFalse(path.exists())
            self.assertEqual(list(path.parent.iterdir()), [])

    def test_sm_samples_drop_startup_and_unsupported_metrics(self):
        samples = [(1.0, '0 1 4'), (3.0, '0 - 4'), (4.0, '0 75 4'),
                   (5.0, '0 85 4'), (8.0, '0 0 4')]
        self.assertEqual(worker.summarize_sm(samples, 2.0, 6.0),
                         {'samples': [75, 85], 'meanPercent': 80, 'targetPercent': 80})


class RecoveryTests(unittest.TestCase):
    def test_allocation_failure_degrades_until_the_last_tier(self):
        error = ValueError('Colab 未完成，已保存 3/10 局面。分配被拒绝（会话数、用量或容量限制）')
        self.assertEqual(pipeline.recover_action(str(error), attempt=1, attempts=3,
                                                 progressed=False, last_tier=False), 'degrade')
        self.assertEqual(pipeline.recover_action(str(error), attempt=1, attempts=3,
                                                 progressed=False, last_tier=True), 'stop')

    def test_dropped_connection_retries_within_the_tier(self):
        dropped = ValueError('Colab 未完成，已保存 92/363 局面。Colab 请求超时')
        self.assertEqual(pipeline.recover_action(str(dropped), attempt=1, attempts=3,
                                                 progressed=True, last_tier=True), 'retry')
        silent = ValueError('Colab 未完成，已保存 0/363 局面。Colab 连接中断')
        self.assertEqual(pipeline.recover_action(str(silent), attempt=1, attempts=3,
                                                 progressed=False, last_tier=True), 'retry')

    def test_retry_stops_when_attempts_are_spent(self):
        dropped = ValueError('Colab 未完成，已保存 92/363 局面。Colab 请求超时')
        self.assertEqual(pipeline.recover_action(str(dropped), attempt=3, attempts=3,
                                                 progressed=True, last_tier=True), 'stop')

    def test_hard_error_without_progress_stops(self):
        broken = ValueError('Colab 未完成，已保存 0/10 局面。GPU 运行信息未通过验证')
        self.assertEqual(pipeline.recover_action(str(broken), attempt=1, attempts=3,
                                                 progressed=False, last_tier=True), 'stop')

    def test_progress_makes_an_unclassified_error_retryable(self):
        killed = ValueError('Colab 未完成，已保存 40/363 局面。CLI 返回错误（未收到工作进程错误）')
        self.assertEqual(pipeline.recover_action(str(killed), attempt=1, attempts=3,
                                                 progressed=True, last_tier=True), 'retry')


if __name__ == '__main__':
    unittest.main()
