import pandas as pd, json, warnings
warnings.filterwarnings('ignore')

df = pd.read_excel('data/data.xlsx', sheet_name='Sheet1')
print('SHAPE', df.shape)
df.to_parquet('data/data.parquet')

print('\n=== 关键字段唯一值 ===')
for c in ['幢id','房屋结构类型名称','房屋建筑类别名称','房屋鉴定类型名称','项目类型名称',
          '鉴定类型','房屋安全鉴定依据名称','房屋抗震鉴定依据','房屋建造年代']:
    if c in df.columns:
        print(f'{c}: nunique={df[c].nunique(dropna=True)}')

print('\n=== 结论分布 ===')
for c in ['鉴定结论-鉴定结论名称','房屋安全鉴定结论名称','房屋综合安全鉴定名称','危房鉴定结论名称']:
    if c in df.columns:
        vc = df[c].astype(str).value_counts().head(15)
        print('\n--',c)
        print(vc.to_string())

print('\n=== 日期范围 ===')
for c in ['房屋检测日期','创建时间戳','房屋检测日期结束日期']:
    if c in df.columns:
        d = pd.to_datetime(df[c], errors='coerce')
        print(c, d.min(), '~', d.max(), 'valid', d.notna().sum())

print('\n=== 缺失率(关键列) ===')
key = ['id','幢id','房屋检测日期','房屋结构类型名称','房屋建造年代','房屋层数','房屋鉴定面积',
       '鉴定结论-现场检查检测情况及主要损坏','鉴定结论-鉴定结论','鉴定结论-鉴定结论名称',
       '房屋安全鉴定依据名称','房屋抗震鉴定依据','房屋安全鉴定结论名称','危房鉴定结论名称']
for c in key:
    if c in df.columns:
        print(f'{c}: {df[c].isna().mean()*100:5.1f}%')

print('\n=== 幢id 重复情况 ===')
print('总记录', len(df), '唯一幢id', df['幢id'].nunique(), '空幢id', df['幢id'].isna().sum())
print('每幢记录数分布:')
print(df.groupby('幢id').size().describe().to_string())
