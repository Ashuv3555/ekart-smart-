import py_compile
path = r'D:\Master data Scper for ekart\ekart-smart\app.py'
with open(path, 'r', encoding='utf-8') as f:
    compile(f.read(), path, 'exec')
print('app.py compiles OK')