"""Execute identical K&R-compatible kernels through a shared USIM harness."""
from usim_metadata import emulator_metadata
from c3_library import library_metadata
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

from execution_metrics import boundary_address, instruction_counts, code_size_without_harness
from check import SEEDS
from shared_suite import REFERENCES, sources

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('cmoc_adapter', ROOT / 'tools/run-cmoc.py')
cmoc_adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cmoc_adapter)


def gnu_vasm_harness():
    """Select undecorated symbols, stack/D arguments, and a D result.

    GCC reads the seed from the stack; vbcc reads D. The common harness
    supplies both. Translate only directives and label spelling.
    """
    lines, active = [], [True]
    for line in (ROOT / 'adapters/kr16-usim.asm').read_text().splitlines():
        words = line.split()
        if not words or line.lstrip().startswith(';'):
            continue
        op = words[0]
        if op == 'ifdef':
            active.append(active[-1] and words[1] == 'VBCC_ABI')
        elif op == 'else':
            active[-1] = active[-2] and not active[-1]
        elif op == 'endc':
            active.pop()
        elif active[-1]:
            if op == 'section':
                line = '        .section .start,\"ax\"'
            elif op == 'endsection':
                continue
            elif op in ('export', 'import'):
                line = '        .global ' + words[1]
            elif not line.startswith(' '):
                line += ':'
            lines.append(line.replace('$', '0x'))
    return '\n'.join(lines) + '\n'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--compiler', choices=('c3', 'wcc', 'cmoc', 'llvm', 'vbcc', 'gcc6809'), required=True)
    parser.add_argument('--optimization', choices=('0', '2', 's', 'z'), required=True)
    parser.add_argument('--json', type=Path, required=True)
    args = parser.parse_args()
    if (args.optimization == 's' and args.compiler not in ('llvm', 'gcc6809')) or (args.optimization == 'z' and args.compiler != 'llvm'):
        parser.error('-Os is supported for LLVM/GCC6809; -Oz is supported only for LLVM')
    build = ROOT / ('build/kr16-' + args.compiler + '-O' + args.optimization)
    build.mkdir(parents=True, exist_ok=True)
    c3base = ROOT / 'build/sources/nitros9-languages/c3'
    toolchain = ROOT / 'build/toolchain'
    env = os.environ.copy()
    gcc_prefix = Path(env.get('GCC6809_PREFIX', ROOT / 'build/gcc6809')).resolve()
    env['C3BASE'] = str(c3base)
    env['C3LW_HOME'] = str(c3base / 'lwbackend')
    env['PATH'] = str(gcc_prefix / 'bin') + os.pathsep + str(ROOT / 'build/vbcc/bin') + os.pathsep + str(ROOT / 'build/llvm/bin') + os.pathsep + os.pathsep.join(str(c3base / 'build/unix' / stage)
                                 for stage in ('exec', 'prep', 'comp', 'optx')) + os.pathsep + str(c3base / 'lwbackend') + os.pathsep + str(toolchain / 'bin') + os.pathsep + env['PATH']
    report = {'compiler': args.compiler.upper(), 'suite': 'kr16',
              'target': '6809 / USIM bare-metal', 'kind': 'runtime',
              'flags': ('optimizer ' + ('off' if args.optimization == '0' else 'on')) if args.compiler in ('c3', 'wcc') else '-O' + args.optimization,
              'revision': env.get('GITHUB_SHA', 'local'), 'rows': [], 'commands': [],
              'cycles': None,
              'instruction_scope': 'Four calls including call/return, ABI shims, support functions and runtime helpers; excludes startup and output'}
    (build / 'commands.log').write_text('')

    def run(command, version_probe=False, stderr_file=None):
        report['commands'].append(command)
        result = subprocess.run(command, cwd=build, env=env, capture_output=True,
                                text=True, timeout=60)
        with (build / 'commands.log').open('a') as log:
            log.write(json.dumps(command) + '\n' + result.stdout + result.stderr)
        if stderr_file is not None:
            stderr_file.write_text(result.stderr)
        if not version_probe or result.returncode not in (0, 1):
            result.check_returncode()
        return result.stdout + result.stderr if version_probe else result.stdout

    try:
        report.update(emulator_metadata(run(['usim', '--version'])))
        if args.compiler in ('c3', 'wcc'):
            revision = (ROOT / 'tools/c3-revision.txt').read_text().strip()
            actual = run(['git', '-C', str(c3base), 'rev-parse', 'HEAD']).strip()
            if actual != revision:
                raise ValueError('nitros9-languages revision mismatch')
            report['toolchain_revision'] = revision
            report['version'] = report['compiler'] + ' ' + revision[:12]
            if args.compiler == 'wcc':
                wcc = c3base.parent / 'wildbits/wdk/wcc'
                report['flags_detail'] = 'wcpp, wcc68 -m' + (', wco68' if args.optimization == '2' else '')
            report['c3_library'] = library_metadata(c3base,json.loads((ROOT/'tools/os9-app-sources.json').read_text())['c_libs']['revision'])
            libraries = ['-L' + str(c3base / 'lwbackend'), '-lc3', '-lc3lw']
        elif args.compiler == 'gcc6809':
            report['version'] = run(['m6809-unknown-elf-gcc', '--version']).splitlines()[0]
            report['release_url'] = 'https://github.com/JKBert/gcc6809'
            report['flags_detail'] = '-m6809 -std=gnu89 -fno-pie -fno-lto -O' + args.optimization
            manifest = gcc_prefix / 'source-manifest.json'
            if manifest.exists():
                report['source_manifest'] = json.loads(manifest.read_text())
            libraries = ['-Wl,--start-group', '-lgcc', '-lc', '-Wl,--end-group']
        elif args.compiler == 'vbcc':
            report['version'] = run(['vbcchc12'], version_probe=True).splitlines()[0]
            manifest = ROOT / 'build/vbcc/COMPILER-PATCH.json'
            report['compiler_patch'] = json.loads(manifest.read_text())
            compiler = Path(shutil.which('vbcchc12', path=env['PATH']))
            if hashlib.sha256(compiler.read_bytes()).hexdigest() != report['compiler_patch']['compiler_sha256']:
                raise ValueError('VBCC compiler does not match the source-build manifest')
            report['version'] += ' + array-offset fix (' + report['compiler_patch']['patch_sha256'][:12] + ')'
            report['release'] = '6809 Release 1 Preview (2026-01-25) + array-offset fix'
            report['release_url'] = 'http://www.compilers.de/vbcc6809_20260125.zip'
            libraries = ['-L' + str(ROOT / 'build/vbcc/targets/6809-sim/lib'), '-lvc']
        elif args.compiler == 'llvm':
            report['version'] = run(['mc6809-clang', '--version']).splitlines()[0]
            if 'llvm-mc6809 SNAPSHOT-20261213 ee84e6754a9c3c091e472ad1bb4db208dabf3b5a' not in report['version']:
                raise ValueError('Unexpected LLVM release version')
            report['release'] = 'SNAPSHOT-20261213'
            report['release_url'] = 'https://github.com/markrvmurray/llvm-mc6809/releases/tag/SNAPSHOT-20261213'
            report['abi_scratch_bytes'] = 24
            libraries = ['-L' + str(ROOT / 'build/llvm/lib/clang/24/lib/mc6809'), '-lclang_rt.builtins', '-L' + str(ROOT / 'build/llvm/lib/clang-runtimes/mc6809/lib'), '-lc']
        else:
            report['version'] = run(['cmoc', '--version']).strip()
            libraries = ['-L' + str(toolchain / 'share/cmoc/lib'), '-lcmoc-std-usim', '-lcmoc-crt-usim']
        if args.compiler in ('vbcc', 'gcc6809'):
            assembler = 'm6809-unknown-elf-as' if args.compiler == 'gcc6809' else 'vasm6809_std'
            linker = 'm6809-unknown-elf-ld' if args.compiler == 'gcc6809' else 'vlink'
            report['assembler_version'] = run([assembler, '--version'] if args.compiler == 'gcc6809' else [assembler], version_probe=True).splitlines()[0]
            report['linker_version'] = run([linker, '--version'] if args.compiler == 'gcc6809' else [linker, '-v'], version_probe=True).splitlines()[0]
            (build / 'harness.s').write_text(gnu_vasm_harness())
            if args.compiler == 'gcc6809':
                run(['m6809-unknown-elf-gcc', '-m6809', '-c', '-o', 'harness.o', 'harness.s'])
            else:
                run(['vasm6809_std', '-Fvobj', '-o', 'harness.o', 'harness.s'])
        elif args.compiler == 'llvm':
            report['assembler_version'] = 'LLVM integrated assembler (same release as clang)'
            report['linker_version'] = run(['mc6809-ld', '--version']).strip()
            # Translate only assembler directives/label spelling, preserving the
            # common harness instructions and compiler-specific ABI branches.
            lines = ['.set LLVM_ABI, 1']
            for line in (ROOT / 'adapters/kr16-usim.asm').read_text().splitlines():
                words = line.split()
                if not words or line.lstrip().startswith(';'):
                    lines.append(line)
                    continue
                op = words[0]
                if op == 'section':
                    line = '        .section .start,"ax"'
                elif op == 'endsection':
                    continue
                elif op in ('export', 'import', 'ifdef'):
                    line = '        ' + {'export': '.globl', 'import': '.extern', 'ifdef': '.ifdef'}[op] + ' ' + words[1]
                elif op in ('else', 'endc'):
                    line = '        ' + {'else': '.else', 'endc': '.endif'}[op]
                elif not line.startswith(' '):
                    line += ':'
                lines.append(line.replace('$', '0x'))
            (build / 'harness.s').write_text('\n'.join(lines) + '\n')
            run(['mc6809-clang', '-mcpu=mc6809', '-fno-pie', '-c', 'harness.s', '-o', 'harness.o'])
        else:
            report['assembler_version'] = run(['lwasm', '--version']).strip()
            report['linker_version'] = run(['lwlink', '--version']).strip()
            harness = ['lwasm', '--format=obj', '-o', 'harness.o']
            if args.compiler in ('cmoc', 'wcc'):
                harness.append('-DCMOC_ABI')
            run([*harness, str(ROOT / 'adapters/kr16-usim.asm')])
        for reference in REFERENCES:
            name = reference.__name__
            row = {'benchmark': name, 'status': 'FAIL'}
            phase = 'source preparation'
            try:
                objects = []
                row['assembly'] = {}
                hashes = {relative: hashlib.sha256((ROOT / 'benchmarks/kr16' / relative).read_bytes()).hexdigest()
                          for relative in sources(name)}
                row['source_files'] = ['benchmarks/kr16/' + relative for relative in sources(name)]
                row['source_sha256'] = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
                row['source_hashes'] = hashes
                phase = 'compilation'
                for relative in sources(name):
                    source = ROOT / 'benchmarks/kr16' / relative
                    stem = source.stem
                    shutil.copyfile(source, build / source.name)
                    if args.compiler in ('c3', 'wcc'):
                        assembly = stem + '.a'
                        if args.compiler == 'wcc':
                            # The host WDK uses the single-pass compiler and CMOC ABI.
                            preprocessed = run([str(wcc / 'CPP/wcpp'), source.name])
                            (build / (stem + '.i')).write_text(preprocessed)
                            run([str(wcc / 'CC09/wcc68'), '-m', stem + '.i', '-o=' + assembly])
                            optimizer = str(wcc / 'COpt/wco68')
                        else:
                            run(['c3', source.name, '-a'])
                            optimizer = 'c3optx'
                        if args.optimization == '2':
                            run([optimizer, assembly, stem + '.opt.a'])
                            assembly = stem + '.opt.a'
                            if args.compiler == 'wcc':
                                # c3-as treats '$' as a hex prefix. Rename only wco68 local labels.
                                raw = (build / assembly).read_text()
                                assembly = stem + '.lw.a'
                                (build / assembly).write_text(re.sub(r'\b_\$(\d+)\b', r'wccLocal\1', raw))
                        run(['c3-as', assembly, '-o=' + stem + '.o'])
                    elif args.compiler == 'vbcc':
                        run(['vbcchc12', '-cpu=6809', '-O=' + ('0' if args.optimization == '0' else '1023'),
                             stem + '.c', '-o=' + stem + '.s'])
                        run(['vasm6809_std', '-nowarn=62', '-opt-branch', '-opt-offset', '-Fvobj',
                             '-o', stem + '.o', stem + '.s'])
                    elif args.compiler == 'gcc6809':
                        run(['m6809-unknown-elf-gcc', '-m6809', '-std=gnu89', '-fno-pie', '-fno-lto',
                             '-O' + args.optimization, '-save-temps=obj', '-c', '-o', stem + '.o', stem + '.c'])
                    elif args.compiler == 'llvm':
                        run(['mc6809-clang', '-mcpu=mc6809', '-std=c89', '-fno-pie', '-fno-lto',
                             '-O' + args.optimization, '-save-temps=obj', '-c', '-o', stem + '.o', stem + '.c'])
                    else:
                        run(['cmoc', '--usim', '-O' + args.optimization, '-i', '-c', '-o', stem + '.o', stem + '.c'])
                    assembly_file = (stem + ('.opt.a' if args.optimization == '2' else '.a')) if args.compiler in ('c3', 'wcc') else stem + '.s'
                    row['assembly'][assembly_file] = (build / assembly_file).read_text()
                    objects.append(stem + '.o')
                phase = 'linking'
                if args.compiler == 'vbcc':
                    maptext = run(['vlink', '-b', 'srec19', '-T', str(ROOT / 'adapters/kr16-vbcc.ld'),
                                   '-M', '-o', name + '.srec', 'harness.o', *objects, *libraries])
                    (build / (name + '.map')).write_text(maptext)
                elif args.compiler == 'gcc6809':
                    run(['m6809-unknown-elf-gcc', '-m6809', '-nostdlib', '-fno-lto',
                         '-Wl,-T,' + str(ROOT / 'adapters/kr16-gcc6809.ld'),
                         '-Wl,-Map,' + name + '.map', '-o', name + '.elf', 'harness.o', *objects, *libraries])
                    run(['m6809-unknown-elf-objcopy', '-O', 'srec', name + '.elf', name + '.srec'])
                elif args.compiler == 'llvm':
                    run(['mc6809-ld', '-T', str(ROOT / 'adapters/kr16-llvm.ld'),
                         '-Map=' + name + '.map', '-o', name + '.elf', 'harness.o', *objects, *libraries])
                    run(['mc6809-objcopy', '-O', 'srec', name + '.elf', name + '.srec'])
                else:
                    run(['lwlink', '--format=srec', '--script=' + str(ROOT / 'adapters/kr16-usim.link'),
                         '--map=' + name + '.map', '-o', name + '.srec', 'harness.o', *objects, *libraries])
                phase = 'execution'
                maptext = (build / (name + '.map')).read_text()
                row['linker_map'] = maptext
                env['USIM_BENCH_BEGIN'] = format(boundary_address(maptext, 'bench_begin'), 'x')
                env['USIM_BENCH_END'] = format(boundary_address(maptext, 'bench_end'), 'x')
                statistics = build / (name + '.instructions.log')
                output = run(['usim', name + '.srec'], stderr_file=statistics)
                counts = instruction_counts(statistics.read_text(), SEEDS)
                row['instructions_by_seed'] = counts
                row['instructions'] = sum(item['instructions'] for item in counts)
                actual = [tuple(int(word, 16) for word in line.split()) for line in output.splitlines()]
                expected = [(seed, reference(seed)) for seed in SEEDS]
                row.update(status='PASS' if actual == expected else 'FAIL', output=output, expected=expected,
                           loaded_bytes=cmoc_adapter.loaded_bytes(build / (name + '.srec')))
                if actual != expected:
                    row.update(error='Checksum mismatch', failure_stage='verification')
                phase = 'size measurement'
                row['code_bytes'], row['harness_bytes'] = code_size_without_harness(maptext, row['loaded_bytes'])
                if args.compiler == 'vbcc':
                    total = 0
                    for obj in objects:
                        sections = re.findall(r'^\s+([0-9a-fA-F]+) - ([0-9a-fA-F]+) ' + re.escape(obj) + r'\(\.text\)', maptext, re.M)
                        if len(sections) != 1:
                            raise ValueError('Expected one vbcc benchmark text section per object')
                        total += int(sections[0][1], 16) - int(sections[0][0], 16)
                    row['kernel_code_bytes'] = total
                elif args.compiler in ('llvm', 'gcc6809'):
                    size_tool = 'm6809-unknown-elf-size' if args.compiler == 'gcc6809' else 'mc6809-size'
                    sizes = run([size_tool, '-A', *objects])
                    sections = re.findall(r'^\.text(?:\.\S+)?\s+(\d+)\s+\d+\s*$', sizes, re.M)
                    if not sections:
                        raise ValueError('No kernel text section')
                    row['kernel_code_bytes'] = sum(map(int, sections))
                else:
                    maptext = (build / (name + '.map')).read_text()
                    total = 0
                    for obj in objects:
                        sections = re.findall(r'^Section: code \(' + re.escape(obj) + r'\) load at [0-9A-Fa-f]+, length ([0-9A-Fa-f]+)$', maptext, re.M)
                        if len(sections) != 1:
                            raise ValueError('Expected one benchmark code section per object')
                        total += int(sections[0], 16)
                    row['kernel_code_bytes'] = total
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                row.update(status='FAIL', error=str(error), failure_stage=phase)
                if isinstance(error, subprocess.CalledProcessError):
                    row['exit_code'] = error.returncode
                    if phase == 'compilation' and error.returncode in (-11, 139):
                        row['error'] = 'Compiler crashed (segmentation fault, exit ' + str(error.returncode) + ')'
            report['rows'].append(row)
            print(name, row['status'])
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        report['error'] = str(error)
        print('Infrastructure error:', error)
    args.json.parent.mkdir(parents=True, exist_ok=True)
    args.json.write_text(json.dumps(report, indent=2) + '\n')
    return 0 if len(report['rows']) == len(REFERENCES) and all(r['status'] == 'PASS' for r in report['rows']) else 1


if __name__ == '__main__':
    raise SystemExit(main())
