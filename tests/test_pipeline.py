import asyncio
import json
import logging
import queue

from triton_telemetry.exceptions import ProviderTimeoutError
from triton_telemetry.logging_engine import TritonQueueHandler, setup_triton_logging


def test_exception_tree_sobrevive_la_cola(tmp_path):
    logger = setup_triton_logging(str(tmp_path / "triton_test.log"))
    try:
        try:
            raise ProviderTimeoutError("timeout simulado")
        except ProviderTimeoutError as err:
            err.add_note("Provider_ID: AWS")
            logger.error("fallo de prueba", exc_info=err)
    finally:
        logger.listener.stop()

    lineas = (tmp_path / "triton_test.log").read_text(encoding="utf-8").splitlines()
    eventos = [json.loads(linea) for linea in lineas]
    evento_error = next(e for e in eventos if e["level"] == "ERROR")

    assert evento_error["exception_tree"]["class"] == "ProviderTimeoutError"
    assert evento_error["exception_tree"]["notes"] == ["Provider_ID: AWS"]
    assert evento_error["timestamp"].endswith("Z")


def test_async_task_se_captura_desde_el_event_loop(tmp_path):
    logger = setup_triton_logging(str(tmp_path / "triton_test.log"))

    async def emitir():
        logger.info("evento desde task")

    async def escenario():
        await asyncio.create_task(emitir(), name="Task-AWS")

    try:
        asyncio.run(escenario())
    finally:
        logger.listener.stop()

    lineas = (tmp_path / "triton_test.log").read_text(encoding="utf-8").splitlines()
    eventos = [json.loads(linea) for linea in lineas]
    evento = next(e for e in eventos if e["message"] == "evento desde task")

    assert evento["async_task"] == "Task-AWS"


def test_prepare_agrega_task_name_cuando_el_record_no_lo_trae():
    handler = TritonQueueHandler(queue.Queue())
    record = logging.LogRecord(
        name="triton_monitor",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="prueba de taskName",
        args=(),
        exc_info=None,
    )
    record.__dict__.pop("taskName", None)

    async def preparar():
        handler.prepare(record)

    async def escenario():
        await asyncio.create_task(preparar(), name="Task-PREPARE")

    asyncio.run(escenario())

    assert record.taskName == "Task-PREPARE"
