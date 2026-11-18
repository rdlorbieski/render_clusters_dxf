"""Trabalho pesado não ocupa o loop HTTP nem roda em paralelo no mesmo processo."""
import asyncio
from contextvars import ContextVar
import importlib
import threading
import unittest
from unittest.mock import patch

router = importlib.import_module('table_pipeline.router')


class CPUStageSchedulingTest(unittest.IsolatedAsyncioTestCase):
    async def test_http_loop_keeps_running_while_inventory_is_busy(self):
        started, release = threading.Event(), threading.Event()

        def inventory(doc, parsed):
            started.set()
            release.wait(2)
            return {'evidence': 'finished'}

        with patch.dict(router._doc_em_memoria, {'job': object()}, clear=True), \
                patch.object(router, 'load_parsed_dwg', return_value=object()), \
                patch.object(router, 'build_inventory', side_effect=inventory):
            task = asyncio.create_task(router.inventory_areas_endpoint('job'))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 1))
                self.assertFalse(task.done(), 'A etapa ocupou o loop HTTP até terminar.')
            finally:
                release.set()
                result = await task
            self.assertEqual(result, {'job_id': 'job', 'evidence': 'finished'})

    async def test_two_requests_do_not_run_cpu_stages_at_the_same_time(self):
        started, release, second_entered = threading.Event(), threading.Event(), threading.Event()
        first_doc, second_doc = object(), object()
        active = 0
        maximum = 0
        counter_lock = threading.Lock()

        def inventory(doc, parsed):
            nonlocal active, maximum
            with counter_lock:
                active += 1
                maximum = max(maximum, active)
            try:
                if doc is first_doc:
                    started.set()
                    release.wait(2)
                else:
                    second_entered.set()
                return {'evidence': 'finished'}
            finally:
                with counter_lock:
                    active -= 1

        with patch.dict(router._doc_em_memoria, {'first': first_doc, 'second': second_doc}, clear=True), \
                patch.object(router, 'load_parsed_dwg', return_value=object()), \
                patch.object(router, 'build_inventory', side_effect=inventory):
            first = asyncio.create_task(router.inventory_areas_endpoint('first'))
            self.assertTrue(await asyncio.to_thread(started.wait, 1))
            second = asyncio.create_task(router.inventory_areas_endpoint('second'))
            try:
                self.assertFalse(await asyncio.to_thread(second_entered.wait, .15))
            finally:
                release.set()
                await asyncio.gather(first, second)
            self.assertEqual(maximum, 1)

    async def test_request_context_reaches_the_cpu_stage(self):
        request_id = ContextVar('test_request_id')
        token = request_id.set('project:inventory')
        try:
            with patch.dict(router._doc_em_memoria, {'job': object()}, clear=True), \
                    patch.object(router, 'load_parsed_dwg', return_value=object()), \
                    patch.object(router, 'build_inventory', side_effect=lambda doc, parsed: {'request': request_id.get()}):
                result = await router.inventory_areas_endpoint('job')
            self.assertEqual(result['request'], 'project:inventory')
        finally:
            request_id.reset(token)
