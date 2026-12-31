"""
Rendering a template in a process of its own, with a limit on its memory and time.

The sandbox keeps a template away from the application, it does not keep it from being a lot of work: a text added to
itself 30 times, "a"|center(10000000000), a macro that calls itself. Jinja2 says to limit that from outside
(https://jinja.palletsprojects.com/sandbox/#security-considerations) and here the operating system does it, so there
is no list of filters and operators to keep up to date (GHSA-rf2h-w485-whw7, GHSA-8x7r-2g5q-7q7h, GHSA-q7g5-84g8-3cjr).

A new process for every render: whatever it used is back with the system when it ends. It is started with subprocess
and not multiprocessing, that one leaves a resource tracker process behind.

Only Linux limits the memory (RLIMIT_AS), elsewhere it is the time alone.
"""
import json
import os
import pickle
import subprocess
import sys
import threading
import time

JINJA2_MAX_RENDER_SECONDS = int(os.getenv("JINJA2_MAX_RENDER_SECONDS", 30))
# What the render may use on top of what Python itself takes
JINJA2_MAX_RENDER_MEMORY_MB = int(os.getenv("JINJA2_MAX_RENDER_MEMORY_MB", 128))
# One at a time, the others wait: a few of them together are more memory than a small container has
_MAX_PROCESSES = 1
_processes = threading.BoundedSemaphore(_MAX_PROCESSES)

# All that the process is given of the environment, a template has no use for what else is in there
_ENVIRONMENT = ('PATH', 'HOME', 'PYTHONHOME', 'PYTHONPATH', 'LD_LIBRARY_PATH', 'TZ', 'TZDIR', 'PYTHONTZPATH', 'LANG',
                'LC_ALL', 'LC_TIME', 'REGEX_TIMEOUT_SECONDS', 'SYSTEMROOT', 'APPDATA', 'USERPROFILE')


class _PlainError(Exception):
    """An error of the render whose own class can't be made here"""


def _as_error(name, message, lineno=1):
    """The exception the render ended with, by its name: nothing of what the process answers is unpickled"""
    import builtins
    import jinja2.exceptions
    if name == 'MemoryError':
        return jinja2.exceptions.SecurityError(message)
    cls = getattr(jinja2.exceptions, name, None) or getattr(builtins, name, None)
    try:
        if issubclass(cls, jinja2.exceptions.TemplateSyntaxError):
            return cls(message, lineno)
        if issubclass(cls, Exception):
            return cls(message)
    except TypeError:
        pass
    return _PlainError(f"{name}: {message}")


def run_isolated(action, template_str, args, max_size):
    """
    :param action: 'render', or 'undeclared' for the names the template uses that are not in args
    :return: the rendered text, or the list of names
    :raises jinja2.exceptions.SecurityError: it took too much memory or time
    """
    from jinja2.exceptions import SecurityError
    deadline = time.monotonic() + JINJA2_MAX_RENDER_SECONDS
    request = pickle.dumps((action, template_str, args, max_size, JINJA2_MAX_RENDER_MEMORY_MB, JINJA2_MAX_RENDER_SECONDS))
    took_too_long = f"Template took longer than {JINJA2_MAX_RENDER_SECONDS} seconds to render"

    if not _processes.acquire(timeout=max(0, JINJA2_MAX_RENDER_SECONDS)):
        raise SecurityError("Other templates are still being rendered, try again later")
    try:
        # run() kills it and waits for its end at a timeout or any other exception
        done = subprocess.run([sys.executable, os.path.abspath(__file__)], input=request, stdout=subprocess.PIPE,
                              env={**{k: os.environ[k] for k in _ENVIRONMENT if k in os.environ}, 'LOGURU_LEVEL': 'WARNING'},
                              timeout=deadline - time.monotonic())
    except subprocess.TimeoutExpired:
        raise SecurityError(took_too_long) from None
    finally:
        _processes.release()

    head, _, body = done.stdout.partition(b'\n')
    if not head:
        # It was stopped before it could answer: by its own limit for the processor time, or the system was out of memory
        raise SecurityError(f"Template could not be rendered, it needs too much memory or time (exit code {done.returncode})")
    answer = json.loads(head)
    if 'error' in answer:
        raise _as_error(answer['error'], answer['message'], answer['lineno'])
    return answer['names'] if action == 'undeclared' else body.decode('utf-8', 'surrogatepass')


def _be_the_one_that_is_ended():
    """When the system (or the container) is out of memory it ends this process, and not the application"""
    try:
        with open('/proc/self/oom_score_adj', 'w') as f:
            f.write('1000')
    except OSError:
        pass


def _room_in_container():
    """How many bytes the container (cgroup v2) has left, None when it has no limit. At its limit the system ends
    processes, nearly always this one, but nearly always is not enough for what else runs in there"""
    def read(name):
        with open(f'/sys/fs/cgroup/{name}') as f:
            return f.read().strip()
    try:
        limit, used = read('memory.max'), int(read('memory.current'))
        if limit == 'max':
            return None
        # Files that were read and are kept in memory, the system lets go of these first
        used -= next(int(line.split()[1]) for line in read('memory.stat').splitlines() if line.startswith('inactive_file '))
        return max(0, int(limit) - used)
    except (OSError, ValueError, StopIteration):
        return None


def _limit_this_process(memory_mb, seconds):
    """:return: the memory that the render may use, in MB"""
    try:
        import resource
    except ImportError:
        return memory_mb
    # Also when the application is gone and nothing is there to stop it any more
    resource.setrlimit(resource.RLIMIT_CPU, (max(1, seconds) + 1, max(1, seconds) + 2))
    if sys.platform.startswith('linux'):
        with open('/proc/self/statm') as f:
            in_use = int(f.read().split()[0]) * resource.getpagesize()
        room = _room_in_container()
        if room is not None:
            # Not all of it, the application goes on meanwhile
            memory_mb = min(memory_mb, room * 2 // 3 // 1024 // 1024)
        limit = in_use + memory_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    return memory_mb


def _main():
    from changedetectionio.jinja2_custom import safe_jinja

    request = sys.stdin.buffer.read()
    memory_mb, seconds = pickle.loads(request)[4:]
    memory_mb = _limit_this_process(memory_mb, seconds)
    body = b''
    try:
        action, template_str, args, max_size = pickle.loads(request)[:4]
        if action == 'undeclared':
            answer = {'names': sorted(safe_jinja.undeclared_here(template_str, args))}
        else:
            body = safe_jinja.render_here(template_str, args, max_size).encode('utf-8', 'surrogatepass')
            answer = {}
    except MemoryError:
        answer = {'error': 'MemoryError', 'message': f"Template needs more than {memory_mb}MB of memory to render", 'lineno': 1}
    except Exception as e:
        # A syntax error's text ends with the line already
        answer = {'error': type(e).__name__, 'message': str(getattr(e, 'message', None) or e)[:2000],
                  'lineno': getattr(e, 'lineno', None) or 1}
    sys.stdout.buffer.write(json.dumps(answer).encode() + b'\n' + body)
    sys.stdout.buffer.flush()
    # Nothing is left to do, and taking apart what a large template made takes time
    os._exit(0)


if __name__ == '__main__':
    # Before anything is loaded
    _be_the_one_that_is_ended()
    # Python puts the directory of this file first, the application is two above it
    sys.path[0] = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    _main()
