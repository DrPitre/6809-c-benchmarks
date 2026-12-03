"""Build the merged LLVM OS-9 runtime with a verified release compiler."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess


def checkout(pin, destination, run, sparse=()):
    destination=Path(destination)
    if not destination.exists():
        destination.mkdir(parents=True)
        run(['git','init',destination])
        run(['git','-C',destination,'remote','add','origin',pin['url']])
        if sparse:
            run(['git','-C',destination,'sparse-checkout','set',*sparse])
        run(['git','-C',destination,'fetch','--depth','1','--filter=blob:none','origin',pin['revision']])
        run(['git','-C',destination,'checkout','--detach','FETCH_HEAD'])
    revision=subprocess.check_output(['git','-C',str(destination),'rev-parse','HEAD'],text=True).strip()
    dirty=subprocess.check_output(['git','-C',str(destination),'status','--porcelain','--untracked-files=no'],text=True)
    if revision!=pin['revision'] or dirty:
        raise SystemExit('Runtime checkout must match the clean pinned revision: '+str(destination))
    return destination


def build_provider(root, prefix, pin, run):
    source=checkout(pin['llvm_runtime'],root/'build/sources/llvm-mc6809',run,
                    ('compiler-rt/lib/builtins/mc6809-os9','compiler-rt/lib/builtins/mc6809'))
    calls=checkout(pin['os_calls'],root/'build/sources/llvm-os9-calls',run)
    runtime=source/'compiler-rt/lib/builtins/mc6809-os9'
    if (runtime/'nitros9-c-libs.revision').read_text().strip()!=pin['os_calls']['revision']:
        raise SystemExit('LLVM runtime and canonical OS-call pins differ')
    compiler=prefix/'bin/mc6809-clang'
    resource=Path(subprocess.check_output([str(compiler),'-print-resource-dir'],text=True).strip())
    project=root/'build/llvm-os9-provider-project'
    project.mkdir(parents=True,exist_ok=True)
    # Use upstream's build rules verbatim, without rebuilding the LLVM compiler.
    (project/'CMakeLists.txt').write_text('''cmake_minimum_required(VERSION 3.20)
project(BakeoffOS9Runtime NONE)
add_custom_target(builtins)
add_subdirectory("${OS9_RUNTIME_SOURCE}" runtime)
''')
    build=root/'build/llvm-os9-provider'
    if build.exists():shutil.rmtree(build)
    run(['cmake','-G','Ninja','-S',project,'-B',build,
         '-DOS9_RUNTIME_SOURCE='+str(runtime),
         '-DCMAKE_C_COMPILER='+str(compiler),'-DCMAKE_AR='+str(prefix/'bin/llvm-ar'),
         '-DNITROS9_C_LIBS_SOURCE_DIR='+str(calls),'-DNITROS9_LWASM='+str(root/'build/toolchain/bin/lwasm'),
         '-DCOMPILER_RT_OUTPUT_DIR='+str(resource),
         '-DCOMPILER_RT_OUTPUT_LIBRARY_DIR='+str(resource/'lib'),
         '-DCOMPILER_RT_INSTALL_LIBRARY_DIR=lib','-DCOMPILER_RT_INSTALL_INCLUDE_DIR=include'])
    run(['cmake','--build',build,'--target','mc6809-os9-runtime','-j2'])
    directory=resource/'lib/mc6809-unknown-os9'
    manifest=directory/'nitros9-os-calls.json'
    data=json.loads(manifest.read_text())
    if data['revision']!=pin['os_calls']['revision']:
        raise SystemExit('Generated OS-call provenance does not match the pin')
    run(['bash',runtime/'tests/run-errno-bindings.sh',calls])
    return {**pin['llvm_runtime'],'os_calls':pin['os_calls'],
            'manifest':data,'manifest_sha256':hashlib.sha256(manifest.read_bytes()).hexdigest(),
            'archive_sha256':hashlib.sha256((directory/'libclang_rt.os9.a').read_bytes()).hexdigest(),
            'headers_sha256':{name:hashlib.sha256((resource/'include'/name).read_bytes()).hexdigest()
                              for name in ('os9.h','os9raw.h')}}


def verify_provider(prefix, metadata):
    compiler=Path(prefix)/'bin/mc6809-clang'
    resource=Path(subprocess.check_output([str(compiler),'-print-resource-dir'],text=True).strip())
    directory=resource/'lib/mc6809-unknown-os9'
    for name,key in [('libclang_rt.os9.a','archive_sha256'),('nitros9-os-calls.json','manifest_sha256')]:
        if hashlib.sha256((directory/name).read_bytes()).hexdigest()!=metadata[key]:
            raise ValueError('LLVM native provider does not match its build manifest: '+name)
    for name,expected in metadata['headers_sha256'].items():
        if hashlib.sha256((resource/'include'/name).read_bytes()).hexdigest()!=expected:
            raise ValueError('LLVM native provider header changed: '+name)
