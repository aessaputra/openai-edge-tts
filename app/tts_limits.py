import threading

MAX_ACTIVE_GENERATIONS = 4
_generation_slots = threading.BoundedSemaphore(MAX_ACTIVE_GENERATIONS)


def acquire_generation_slot():
    return _generation_slots.acquire(blocking=False)


def release_generation_slot():
    _generation_slots.release()
