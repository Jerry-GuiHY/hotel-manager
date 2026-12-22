// 全国省级行政区统一选项：所有省份下拉框共用，避免手工输入或缺少选项
export const PROVINCES = [
  "北京", "天津", "河北", "山西", "内蒙古",
  "辽宁", "吉林", "黑龙江", "上海", "江苏",
  "浙江", "安徽", "福建", "江西", "山东",
  "河南", "湖北", "湖南", "广东", "广西",
  "海南", "重庆", "四川", "贵州", "云南",
  "西藏", "陕西", "甘肃", "青海", "宁夏",
  "新疆", "台湾", "香港", "澳门",
];

// 生成下拉选项：始终带“未填写”，并保留历史数据中已存在但不在标准清单内的写法
export function provinceOptions(current = "") {
  const list = PROVINCES.map((p) => [p, p]);
  const cur = String(current || "").trim();
  if (cur && !PROVINCES.includes(cur)) list.push([cur, cur]);
  return [["", "未填写"], ...list];
}
