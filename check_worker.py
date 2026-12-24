path = r'D:\Master data Scper for ekart\ekart-smart\core\bagscreator.py'
with open(path, 'r', encoding='utf-8', errors='replace') as f:
    content = f.readlines()
for i, line in enumerate(content, 1):
    if 'worker' in line.lower():
        print(f'{i}: {line.strip()}')