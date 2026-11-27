import pandas as pd, warnings, re
warnings.filterwarnings('ignore')
df = pd.read_parquet('data/data.parquet')

miss = df['房屋结构类型名称'].isna()
print('=== 缺结构类型的 16% 是什么 ===')
for c in ['项目类型名称','鉴定类型','房屋鉴定类型名称','房屋安全鉴定依据名称']:
    print('\n--', c)
    print(df.loc[miss, c].astype(str).value_counts().head(8).to_string())

print('\n=== 标准名称 TOP20 (原始) ===')
print(df['房屋安全鉴定依据名称'].astype(str).value_counts().head(20).to_string())

print('\n=== 提取标准号后的分布 ===')
def norm(s):
    if pd.isna(s): return None
    m = re.findall(r'[A-Z]{2,3}\s*/?\s*T?\s*\d{3,5}\s*[-—]\s*\d{4}', str(s))
    if m: return ' / '.join(sorted(set(x.replace(' ','') for x in m)))
    return 'NO_CODE:'+str(s)[:40]
print(df['房屋安全鉴定依据名称'].map(norm).value_counts().head(25).to_string())

print('\n=== 结构类型 ===')
print(df['房屋结构类型名称'].value_counts(dropna=False).to_string())
print('\n=== 建筑类别 ===')
print(df['房屋建筑类别名称'].value_counts(dropna=False).to_string())
