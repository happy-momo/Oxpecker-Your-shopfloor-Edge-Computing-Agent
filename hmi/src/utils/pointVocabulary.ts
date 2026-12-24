// pointVocabulary — deterministic industrial point-name → metric semantics.
//
// WHY: the AI-suggest path (LLM) is optional and unstable on small local
// models, but scan-configured assets still deserve sensible metric keys and
// units. A vocabulary lookup covers the majority of real PLC point names
// (naming conventions converge hard in industry: Siemens-style CamelCase,
// snake_case tags, common abbreviations) with ZERO nondeterminism — a hit
// fills key/unit/description, a miss keeps the slug, the operator edits.
//
// MATCHING: normalize both sides (strip separators, lowercase) and test
// whether the normalized point name CONTAINS the normalized pattern. Longest
// pattern wins so "motor_current_a" beats "current" on a hit. The pattern
// list is deliberately generous — the slug fallback is always correct-but-
// ugly, so a false hit is worse than a miss: patterns therefore map only
// unambiguous physical quantities, never generic words like "in"/"out".
//
// FALSE-HIT DISCIPLINE (kept deliberately out of the list):
//   * bare "press"  — would hit asset names like PressLine
//   * bare "ph"     — hits "Phase…"/"throughput"
//   * bare "rh"     — hits "throughput"
//   * bare "total"  — hits "TotalPressure" (a pressure, not a count)
//   * bare "load"/"count"-style words stay but rely on longest-wins for
//     compounds (LoadCellForce → force, GoodPartCount → count)
// Domains covered: temperature, pressure, vibration, electrical, flow/level,
// speed/position/mechanical, timing, vacuum/air, steam/energy, water/env,
// machine-state words (mode/faultcode are numeric on real PLCs), counters.

export interface VocabEntry {
  /** normalized metric key suggested for the point */
  key: string
  /** engineering unit (matches the simulator's EngineeringUnit spellings) */
  unit: string
  /** short bilingual description seed for the metric row */
  desc: string
}

// normalized pattern → semantics. Keys are lowercase with ALL separators
// removed so "Motor_Current", "motorCurrent" and "MOTORCURRENT" all match.
const VOCAB: Array<[string, VocabEntry]> = [
  // ── temperature ─────────────────────────────────────────────────────────
  ['oiltemp', { key: 'oil_temp', unit: 'degC', desc: '油温 Oil temperature' }],
  ['oiltanktemp', { key: 'oil_temp', unit: 'degC', desc: '油箱油温 Oil tank temperature' }],
  ['hydtemp', { key: 'oil_temp', unit: 'degC', desc: '液压油温 Hydraulic oil temperature' }],
  ['hydraulicoiltemp', { key: 'oil_temp', unit: 'degC', desc: '液压油温 Hydraulic oil temperature' }],
  ['motortemp', { key: 'motor_temp', unit: 'degC', desc: '电机温度 Motor temperature' }],
  ['enginetemp', { key: 'motor_temp', unit: 'degC', desc: '电机温度 Motor temperature' }],
  ['pumpmotortemp', { key: 'motor_temp', unit: 'degC', desc: '泵电机温度 Pump motor temperature' }],
  ['windingtemp', { key: 'winding_temp', unit: 'degC', desc: '绕组温度 Winding temperature' }],
  ['bearingtemp', { key: 'bearing_temp', unit: 'degC', desc: '轴承温度 Bearing temperature' }],
  ['bushtemp', { key: 'bearing_temp', unit: 'degC', desc: '轴瓦温度 Bush temperature' }],
  ['ambtemp', { key: 'ambient_temp', unit: 'degC', desc: '环境温度 Ambient temperature' }],
  ['ambienttemperature', { key: 'ambient_temp', unit: 'degC', desc: '环境温度 Ambient temperature' }],
  ['roomtemp', { key: 'ambient_temp', unit: 'degC', desc: '环境温度 Ambient temperature' }],
  ['outdoortemp', { key: 'outdoor_temp', unit: 'degC', desc: '室外温度 Outdoor temperature' }],
  ['servotemp', { key: 'servo_temp', unit: 'degC', desc: '伺服温度 Servo temperature' }],
  ['spindletemp', { key: 'spindle_temp', unit: 'degC', desc: '主轴温度 Spindle temperature' }],
  ['coolanttemp', { key: 'coolant_temp', unit: 'degC', desc: '冷却液温度 Coolant temperature' }],
  ['chambertemp', { key: 'chamber_temp', unit: 'degC', desc: '炉腔/腔体温度 Chamber temperature' }],
  ['kilntemp', { key: 'kiln_temp', unit: 'degC', desc: '窑炉温度 Kiln temperature' }],
  ['furnacetemp', { key: 'furnace_temp', unit: 'degC', desc: '炉温 Furnace temperature' }],
  ['moldtemp', { key: 'mold_temp', unit: 'degC', desc: '模具温度 Mold temperature' }],
  ['mouldtemp', { key: 'mold_temp', unit: 'degC', desc: '模具温度 Mould temperature' }],
  ['dietemp', { key: 'die_temp', unit: 'degC', desc: '模温 Die temperature' }],
  ['processtemp', { key: 'process_temp', unit: 'degC', desc: '工艺温度 Process temperature' }],
  ['materialtemp', { key: 'material_temp', unit: 'degC', desc: '物料温度 Material temperature' }],
  ['producttemp', { key: 'product_temp', unit: 'degC', desc: '产品温度 Product temperature' }],
  ['supplyairtemp', { key: 'supply_air_temp', unit: 'degC', desc: '送风温度 Supply air temperature' }],
  ['returnairtemp', { key: 'return_air_temp', unit: 'degC', desc: '回风温度 Return air temperature' }],
  ['airtemp', { key: 'air_temp', unit: 'degC', desc: '气温 Air temperature' }],
  ['watertemp', { key: 'water_temp', unit: 'degC', desc: '水温 Water temperature' }],
  ['steamtemp', { key: 'steam_temp', unit: 'degC', desc: '蒸汽温度 Steam temperature' }],
  ['exhausttemp', { key: 'exhaust_temp', unit: 'degC', desc: '排烟/排气温度 Exhaust temperature' }],
  ['surfacetemp', { key: 'surface_temp', unit: 'degC', desc: '表面温度 Surface temperature' }],
  ['temp', { key: 'temperature', unit: 'degC', desc: '温度 Temperature' }],
  ['temperature', { key: 'temperature', unit: 'degC', desc: '温度 Temperature' }],
  ['celsius', { key: 'temperature', unit: 'degC', desc: '温度 Temperature' }],
  // ── pressure ────────────────────────────────────────────────────────────
  ['oilpressure', { key: 'oil_pressure_bar', unit: 'bar', desc: '液压油压 Hydraulic oil pressure' }],
  ['hydpressure', { key: 'oil_pressure_bar', unit: 'bar', desc: '液压压力 Hydraulic pressure' }],
  ['hydraulicpressure', { key: 'oil_pressure_bar', unit: 'bar', desc: '液压压力 Hydraulic pressure' }],
  ['accumulatorpressure', { key: 'accumulator_pressure_bar', unit: 'bar', desc: '蓄能器压力 Accumulator pressure' }],
  ['systempressure', { key: 'system_pressure_bar', unit: 'bar', desc: '系统压力 System pressure' }],
  ['airpressure', { key: 'air_pressure_bar', unit: 'bar', desc: '气压 Air pressure' }],
  ['compressedairpressure', { key: 'air_pressure_bar', unit: 'bar', desc: '压缩空气压力 Compressed air pressure' }],
  ['supplypressure', { key: 'supply_pressure_bar', unit: 'bar', desc: '供气/供液压力 Supply pressure' }],
  ['suctionpressure', { key: 'suction_pressure_bar', unit: 'bar', desc: '吸入压力 Suction pressure' }],
  ['dischargepressure', { key: 'discharge_pressure_bar', unit: 'bar', desc: '排出压力 Discharge pressure' }],
  ['outletpressure', { key: 'outlet_pressure_bar', unit: 'bar', desc: '出口压力 Outlet pressure' }],
  ['inletpressure', { key: 'inlet_pressure_bar', unit: 'bar', desc: '入口压力 Inlet pressure' }],
  ['differentialpressure', { key: 'dp_pressure_bar', unit: 'bar', desc: '压差 Differential pressure' }],
  ['steampressure', { key: 'steam_pressure_bar', unit: 'bar', desc: '蒸汽压力 Steam pressure' }],
  ['gaspressure', { key: 'gas_pressure_bar', unit: 'bar', desc: '气体压力 Gas pressure' }],
  ['waterpressure', { key: 'water_pressure_bar', unit: 'bar', desc: '水压 Water pressure' }],
  ['tirepressure', { key: 'tire_pressure_bar', unit: 'bar', desc: '胎压 Tire pressure' }],
  ['pressurempa', { key: 'pressure_mpa', unit: 'MPa', desc: '压力(MPa) Pressure (MPa)' }],
  ['pressurekpa', { key: 'pressure_kpa', unit: 'kPa', desc: '压力(kPa) Pressure (kPa)' }],
  ['pressurebar', { key: 'pressure_bar', unit: 'bar', desc: '压力 Pressure' }],
  ['pressbar', { key: 'pressure_bar', unit: 'bar', desc: '压力 Pressure' }],
  ['pressure', { key: 'pressure_bar', unit: 'bar', desc: '压力 Pressure' }],
  // ── vibration ───────────────────────────────────────────────────────────
  ['slidevibration', { key: 'slide_vibration', unit: 'mm/s', desc: '滑块振动 Slide vibration' }],
  ['pumpvibration', { key: 'pump_vibration', unit: 'mm/s', desc: '泵组振动 Pump vibration' }],
  ['vibpump', { key: 'pump_vibration', unit: 'mm/s', desc: '泵组振动 Pump vibration' }],
  ['pumpvib', { key: 'pump_vibration', unit: 'mm/s', desc: '泵组振动 Pump vibration' }],
  ['motorvibration', { key: 'motor_vibration', unit: 'mm/s', desc: '电机振动 Motor vibration' }],
  ['vibmotor', { key: 'motor_vibration', unit: 'mm/s', desc: '电机振动 Motor vibration' }],
  ['motorvib', { key: 'motor_vibration', unit: 'mm/s', desc: '电机振动 Motor vibration' }],
  ['fanvibration', { key: 'fan_vibration', unit: 'mm/s', desc: '风机振动 Fan vibration' }],
  ['framevibration', { key: 'frame_vibration', unit: 'mm/s', desc: '机架振动 Frame vibration' }],
  ['bearingvibration', { key: 'bearing_vibration', unit: 'mm/s', desc: '轴承振动 Bearing vibration' }],
  ['vibbearing', { key: 'bearing_vibration', unit: 'mm/s', desc: '轴承振动 Bearing vibration' }],
  ['bearingvib', { key: 'bearing_vibration', unit: 'mm/s', desc: '轴承振动 Bearing vibration' }],
  ['vibbrg', { key: 'bearing_vibration', unit: 'mm/s', desc: '轴承振动 Bearing vibration' }],
  ['brgvib', { key: 'bearing_vibration', unit: 'mm/s', desc: '轴承振动 Bearing vibration' }],
  ['axialvibration', { key: 'axial_vibration', unit: 'mm/s', desc: '轴向振动 Axial vibration' }],
  ['radialvibration', { key: 'radial_vibration', unit: 'mm/s', desc: '径向振动 Radial vibration' }],
  ['horizontalvibration', { key: 'h_vibration', unit: 'mm/s', desc: '水平振动 Horizontal vibration' }],
  ['verticalvibration', { key: 'v_vibration', unit: 'mm/s', desc: '垂直振动 Vertical vibration' }],
  ['vibrationvelocity', { key: 'vibration', unit: 'mm/s', desc: '振动速度 Vibration velocity' }],
  ['vibrationspeed', { key: 'vibration', unit: 'mm/s', desc: '振动速度 Vibration velocity' }],
  ['vibrationaccel', { key: 'vibration_g', unit: 'g', desc: '振动加速度 Vibration acceleration' }],
  ['acceleration', { key: 'acceleration_g', unit: 'g', desc: '加速度 Acceleration' }],
  ['vibr', { key: 'vibration', unit: 'mm/s', desc: '振动 Vibration' }],
  ['vib', { key: 'vibration', unit: 'mm/s', desc: '振动 Vibration' }],
  ['vibration', { key: 'vibration', unit: 'mm/s', desc: '振动 Vibration' }],
  // ── electrical ──────────────────────────────────────────────────────────
  ['motorcurrent', { key: 'motor_current_a', unit: 'A', desc: '主电机电流 Motor current' }],
  ['pumpcurrent', { key: 'pump_current_a', unit: 'A', desc: '泵电流 Pump current' }],
  ['fancurrent', { key: 'fan_current_a', unit: 'A', desc: '风机电流 Fan current' }],
  ['servocurrent', { key: 'servo_current_a', unit: 'A', desc: '伺服电流 Servo current' }],
  ['spindlecurrent', { key: 'spindle_current_a', unit: 'A', desc: '主轴电流 Spindle current' }],
  ['heatercurrent', { key: 'heater_current_a', unit: 'A', desc: '加热器电流 Heater current' }],
  ['phasecurrent', { key: 'phase_current_a', unit: 'A', desc: '相电流 Phase current' }],
  ['statorcurrent', { key: 'stator_current_a', unit: 'A', desc: '定子电流 Stator current' }],
  ['armaturecurrent', { key: 'armature_current_a', unit: 'A', desc: '电枢电流 Armature current' }],
  ['maincurrent', { key: 'main_current_a', unit: 'A', desc: '总电流 Main current' }],
  ['leakagecurrent', { key: 'leakage_current_a', unit: 'mA', desc: '泄漏电流 Leakage current' }],
  ['excitationcurrent', { key: 'excitation_current_a', unit: 'A', desc: '励磁电流 Excitation current' }],
  ['current', { key: 'current_a', unit: 'A', desc: '电流 Current' }],
  ['amps', { key: 'current_a', unit: 'A', desc: '电流 Current' }],
  ['amp', { key: 'current_a', unit: 'A', desc: '电流 Current' }],
  ['motorvoltage', { key: 'motor_voltage_v', unit: 'V', desc: '电机电压 Motor voltage' }],
  ['supplyvoltage', { key: 'supply_voltage_v', unit: 'V', desc: '供电电压 Supply voltage' }],
  ['dcvoltage', { key: 'dc_voltage_v', unit: 'V', desc: '直流电压 DC voltage' }],
  ['busvoltage', { key: 'bus_voltage_v', unit: 'V', desc: '母线电压 DC bus voltage' }],
  ['voltage', { key: 'voltage_v', unit: 'V', desc: '电压 Voltage' }],
  ['volts', { key: 'voltage_v', unit: 'V', desc: '电压 Voltage' }],
  ['motorpower', { key: 'motor_power_kw', unit: 'kW', desc: '电机功率 Motor power' }],
  ['activepower', { key: 'active_power_kw', unit: 'kW', desc: '有功功率 Active power' }],
  ['reactivepower', { key: 'reactive_power_kvar', unit: 'kvar', desc: '无功功率 Reactive power' }],
  ['power', { key: 'power_kw', unit: 'kW', desc: '功率 Power' }],
  ['kw', { key: 'power_kw', unit: 'kW', desc: '功率 Power' }],
  ['energy', { key: 'energy_kwh', unit: 'kWh', desc: '电能 Energy' }],
  ['kwh', { key: 'energy_kwh', unit: 'kWh', desc: '电能 Energy' }],
  ['frequency', { key: 'freq_hz', unit: 'Hz', desc: '频率 Frequency' }],
  ['freq', { key: 'freq_hz', unit: 'Hz', desc: '频率 Frequency' }],
  ['powerfactor', { key: 'power_factor', unit: '', desc: '功率因数 Power factor' }],
  ['insulation', { key: 'insulation_mohm', unit: 'MΩ', desc: '绝缘电阻 Insulation resistance' }],
  // ── flow / level ────────────────────────────────────────────────────────
  ['oilflow', { key: 'oil_flow_lpm', unit: 'L/min', desc: '油流量 Oil flow' }],
  ['waterflow', { key: 'water_flow_m3h', unit: 'm3/h', desc: '水流量 Water flow' }],
  ['steamflow', { key: 'steam_flow_kgh', unit: 'kg/h', desc: '蒸汽流量 Steam flow' }],
  ['gasflow', { key: 'gas_flow_m3h', unit: 'm3/h', desc: '气体流量 Gas flow' }],
  ['airflow', { key: 'airflow_m3h', unit: 'm3/h', desc: '气流量 Air flow' }],
  ['coolantflow', { key: 'coolant_flow_lpm', unit: 'L/min', desc: '冷却液流量 Coolant flow' }],
  ['totalflow', { key: 'total_flow_m3', unit: 'm3', desc: '累计流量 Totalized flow' }],
  ['flowrate', { key: 'flow_m3h', unit: 'm3/h', desc: '流量 Flow rate' }],
  ['flow', { key: 'flow_m3h', unit: 'm3/h', desc: '流量 Flow' }],
  ['oillevel', { key: 'oil_level', unit: '%', desc: '油位 Oil level' }],
  ['fuellevel', { key: 'fuel_level', unit: '%', desc: '燃油液位 Fuel level' }],
  ['tanklevel', { key: 'tank_level', unit: '%', desc: '液位 Tank level' }],
  ['liquidlevel', { key: 'tank_level', unit: '%', desc: '液位 Liquid level' }],
  ['waterlevel', { key: 'water_level', unit: '%', desc: '水位 Water level' }],
  ['level', { key: 'level', unit: '%', desc: '液位 Level' }],
  // ── speed / position / mechanical ───────────────────────────────────────
  ['cyclespeed', { key: 'cycle_speed_spm', unit: 'spm', desc: '每分钟冲次 Strokes per minute' }],
  ['strokes', { key: 'strokes_spm', unit: 'spm', desc: '冲次 Strokes' }],
  ['beltspeed', { key: 'belt_speed_mps', unit: 'm/s', desc: '带速 Belt speed' }],
  ['conveyorspeed', { key: 'conveyor_speed_mps', unit: 'm/s', desc: '输送带速 Conveyor speed' }],
  ['linespeed', { key: 'line_speed_mps', unit: 'm/s', desc: '线速 Line speed' }],
  ['windspeed', { key: 'wind_speed_mps', unit: 'm/s', desc: '风速 Wind speed' }],
  ['fanspeed', { key: 'fan_speed_rpm', unit: 'rpm', desc: '风机转速 Fan speed' }],
  ['pumpspeed', { key: 'pump_speed_rpm', unit: 'rpm', desc: '泵转速 Pump speed' }],
  ['spindlespeed', { key: 'spindle_speed_rpm', unit: 'rpm', desc: '主轴转速 Spindle speed' }],
  ['rotationspeed', { key: 'rpm', unit: 'rpm', desc: '转速 Rotation speed' }],
  ['motorspeed', { key: 'motor_speed_rpm', unit: 'rpm', desc: '电机转速 Motor speed' }],
  ['rpm', { key: 'rpm', unit: 'rpm', desc: '转速 RPM' }],
  ['speed', { key: 'speed', unit: '', desc: '速度 Speed' }],
  ['valveposition', { key: 'valve_position_pct', unit: '%', desc: '阀位 Valve position' }],
  ['valveopening', { key: 'valve_position_pct', unit: '%', desc: '阀开度 Valve opening' }],
  ['slideposition', { key: 'slide_position_mm', unit: 'mm', desc: '滑块位置 Slide position' }],
  ['axisposition', { key: 'axis_position_mm', unit: 'mm', desc: '轴位置 Axis position' }],
  ['strokeposition', { key: 'stroke_position_mm', unit: 'mm', desc: '行程位置 Stroke position' }],
  ['displacement', { key: 'displacement_mm', unit: 'mm', desc: '位移 Displacement' }],
  ['position', { key: 'position_mm', unit: 'mm', desc: '位置 Position' }],
  ['gap', { key: 'gap_mm', unit: 'mm', desc: '间隙 Gap' }],
  ['clearance', { key: 'clearance_mm', unit: 'mm', desc: '间隙 Clearance' }],
  ['thickness', { key: 'thickness_mm', unit: 'mm', desc: '厚度 Thickness' }],
  ['diameter', { key: 'diameter_mm', unit: 'mm', desc: '直径 Diameter' }],
  ['width', { key: 'width_mm', unit: 'mm', desc: '宽度 Width' }],
  ['length', { key: 'length_mm', unit: 'mm', desc: '长度 Length' }],
  ['distance', { key: 'distance_mm', unit: 'mm', desc: '距离 Distance' }],
  ['torque', { key: 'torque_nm', unit: 'Nm', desc: '扭矩 Torque' }],
  ['force', { key: 'force_kn', unit: 'kN', desc: '力 Force' }],
  ['pressureforce', { key: 'press_force_kn', unit: 'kN', desc: '压机力 Press force' }],
  ['loadcell', { key: 'loadcell_kn', unit: 'kN', desc: '称重传感器 Load cell' }],
  ['load', { key: 'load_t', unit: 't', desc: '载荷 Load' }],
  ['weight', { key: 'weight_kg', unit: 'kg', desc: '重量 Weight' }],
  ['hoistload', { key: 'hoist_load_t', unit: 't', desc: '起重量 Hoist load' }],
  // ── process timing ──────────────────────────────────────────────────────
  ['cycletime', { key: 'cycle_time_s', unit: 's', desc: '循环/冲次周期 Cycle time' }],
  ['tacttime', { key: 'tact_time_s', unit: 's', desc: '节拍时间 Tact time' }],
  ['idletime', { key: 'idle_time_s', unit: 's', desc: '空闲时长 Idle time' }],
  ['downtime', { key: 'downtime_s', unit: 's', desc: '停机时长 Downtime' }],
  ['pausetime', { key: 'pause_time_s', unit: 's', desc: '暂停时长 Pause time' }],
  ['responsetime', { key: 'response_time_ms', unit: 'ms', desc: '响应时间 Response time' }],
  ['uptime', { key: 'uptime_s', unit: 's', desc: '运行时长 Uptime' }],
  ['runtime', { key: 'runtime_s', unit: 's', desc: '运行时长 Runtime' }],
  ['runhours', { key: 'run_hours_h', unit: 'h', desc: '累计运行小时 Run hours' }],
  ['hours', { key: 'hours_h', unit: 'h', desc: '小时 Hours' }],
  // ── vacuum / air ────────────────────────────────────────────────────────
  ['vacuum', { key: 'vacuum_kpa', unit: 'kPa', desc: '真空负压 Vacuum' }],
  ['vac', { key: 'vacuum_kpa', unit: 'kPa', desc: '真空 Vacuum' }],
  ['dewpoint', { key: 'dew_point_degC', unit: 'degC', desc: '露点 Dew point' }],
  ['humidity', { key: 'humidity_pct', unit: '%RH', desc: '湿度 Humidity' }],
  // ── steam / energy ──────────────────────────────────────────────────────
  ['steamconsumption', { key: 'steam_consumption_kg', unit: 'kg', desc: '蒸汽消耗 Steam consumption' }],
  ['gasconsumption', { key: 'gas_consumption_m3', unit: 'm3', desc: '燃气消耗 Gas consumption' }],
  ['waterconsumption', { key: 'water_consumption_m3', unit: 'm3', desc: '水耗 Water consumption' }],
  ['compressedairconsumption', { key: 'air_consumption_m3', unit: 'm3', desc: '压缩空气耗量 Compressed air consumption' }],
  // ── water / environment ─────────────────────────────────────────────────
  ['phvalue', { key: 'ph', unit: 'pH', desc: '酸碱度 pH value' }],
  ['conductivity', { key: 'conductivity_us', unit: 'µS/cm', desc: '电导率 Conductivity' }],
  ['turbidity', { key: 'turbidity_ntu', unit: 'NTU', desc: '浊度 Turbidity' }],
  ['dissolvedoxygen', { key: 'do_mgl', unit: 'mg/L', desc: '溶解氧 Dissolved oxygen' }],
  ['oxygen', { key: 'o2_pct', unit: '%', desc: '氧含量 Oxygen content' }],
  ['co2', { key: 'co2_ppm', unit: 'ppm', desc: '二氧化碳 CO2' }],
  ['nox', { key: 'nox_ppm', unit: 'ppm', desc: '氮氧化物 NOx' }],
  ['sox', { key: 'sox_ppm', unit: 'ppm', desc: '硫氧化物 SOx' }],
  ['noise', { key: 'noise_db', unit: 'dB', desc: '噪声 Noise' }],
  ['sound', { key: 'sound_db', unit: 'dB', desc: '声音 Sound' }],
  // ── machine-state words (numeric on real PLCs; bools are filtered by scan) ──
  ['faultcode', { key: 'fault_code', unit: '', desc: '故障码 Fault code' }],
  ['faultnr', { key: 'fault_code', unit: '', desc: '故障号 Fault number' }],
  ['alarmcode', { key: 'alarm_code', unit: '', desc: '报警码 Alarm code' }],
  ['errorcode', { key: 'error_code', unit: '', desc: '错误码 Error code' }],
  ['opmode', { key: 'mode', unit: '', desc: '运行模式 Operating mode' }],
  ['operatingmode', { key: 'mode', unit: '', desc: '运行模式 Operating mode' }],
  ['mode', { key: 'mode', unit: '', desc: '模式 Mode' }],
  ['speedsetpoint', { key: 'speed_sp', unit: '', desc: '速度设定 Speed setpoint' }],
  ['setpoint', { key: 'setpoint', unit: '', desc: '设定值 Setpoint' }],
  // ── counters / production ───────────────────────────────────────────────
  ['productioncount', { key: 'production_count', unit: '', desc: '生产计数 Production count' }],
  ['goodcount', { key: 'good_count', unit: '', desc: '合格数 Good count' }],
  ['ngcount', { key: 'ng_count', unit: '', desc: '不良数 NG count' }],
  ['rejectcount', { key: 'reject_count', unit: '', desc: '剔除数 Reject count' }],
  ['scrapcount', { key: 'scrap_count', unit: '', desc: '废品数 Scrap count' }],
  ['totalcount', { key: 'total_count', unit: '', desc: '累计计数 Total count' }],
  ['totalizer', { key: 'totalizer', unit: '', desc: '累计量 Totalizer' }],
  ['counter', { key: 'count', unit: '', desc: '计数 Counter' }],
  ['count', { key: 'count', unit: '', desc: '计数 Count' }],
  ['pieces', { key: 'pieces', unit: '', desc: '件数 Pieces' }],
  ['parts', { key: 'parts', unit: '', desc: '件数 Parts' }],
  ['oee', { key: 'oee_pct', unit: '%', desc: '设备综合效率 OEE' }],
  ['efficiency', { key: 'efficiency_pct', unit: '%', desc: '效率 Efficiency' }],
]

/** normalize: strip every non-alphanumeric so camelCase/snake_case/dotted
 *  spellings collapse onto one comparable string ("Motor_Current_A" →
 *  "motorcurrenta"). */
function normalize(s: string): string {
  return s.toLowerCase().replace(/[^a-z0-9]/g, '')
}

export interface VocabMatch {
  key: string
  unit: string
  desc: string
  /** the vocab pattern that hit (for operator-facing hints / tests) */
  pattern: string
}

/** Look up a discovered point (path tail or browse name) in the vocabulary.
 *  Longest contained pattern wins; returns null on a miss — the caller keeps
 *  its slug fallback. */
export function lookupPointVocab(name: string): VocabMatch | null {
  const norm = normalize(name || '')
  if (!norm) return null
  let best: VocabMatch | null = null
  for (const [pattern, entry] of VOCAB) {
    if (!norm.includes(pattern)) continue
    if (!best || pattern.length > best.pattern.length) {
      best = { ...entry, pattern }
    }
  }
  return best
}
