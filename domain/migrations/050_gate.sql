-- 仓口复核装车建议：车辆待办队列、班次额度与随车测温证据。
-- 温度一律以摄氏度规范化值参与合温判定，华氏/开尔文只影响原始上报与显示。

CREATE TABLE gate_shift(
    code TEXT PRIMARY KEY,              -- 班次标识，如 2026-12-09-day
    day TEXT NOT NULL DEFAULT '',       -- 业务日期
    label TEXT NOT NULL DEFAULT '',     -- 班次说明
    capacity INTEGER NOT NULL DEFAULT 1 CHECK(capacity BETWEEN 1 AND 99),
    occupied_ticket TEXT,               -- 当前占用本班额度的原单
    occupied_by TEXT,                   -- 占额操作人
    occupied_at INTEGER,
    CHECK((occupied_ticket IS NULL)=(occupied_by IS NULL))
);

CREATE TABLE gate_task(
    ticket TEXT PRIMARY KEY,            -- 原单号（同时镜像到 loading_advice.reference）
    vehicle TEXT NOT NULL UNIQUE,       -- 车号：热查询报出的可领车号
    shift TEXT NOT NULL REFERENCES gate_shift(code),
    lane TEXT NOT NULL REFERENCES cold_lane(code),
    cargo TEXT NOT NULL DEFAULT '',
    contract INTEGER NOT NULL REFERENCES contract(id),
    at INTEGER NOT NULL CHECK(at>=0),   -- 建单时的复核业务时钟
    clock INTEGER NOT NULL CHECK(clock>=0), -- 最近一次复核使用的业务时钟
    deadline INTEGER NOT NULL DEFAULT 0 CHECK(deadline>=0), -- 今天末班截止时间
    last_departure INTEGER NOT NULL DEFAULT 0 CHECK(last_departure IN (0,1)),
    cargo_value INTEGER NOT NULL DEFAULT 0 CHECK(cargo_value>=0),
    high_value INTEGER NOT NULL DEFAULT 0 CHECK(high_value IN (0,1)),
    priority INTEGER NOT NULL DEFAULT 100 CHECK(priority BETWEEN 0 AND 1000000),
    evidence TEXT NOT NULL DEFAULT 'gate' CHECK(evidence IN ('gate','lane','probe')),
    probe TEXT REFERENCES probe(code),
    temp_c REAL,                        -- 最近规范化温度（摄氏度），热查询直接读列
    temp_quality TEXT,                  -- measured/alternate/substitute/missing
    temp_source TEXT,
    temp_digest TEXT,                   -- 只覆盖规范化证据的指纹，与温标/单位无关
    eligible INTEGER NOT NULL DEFAULT 0 CHECK(eligible IN (0,1)), -- 是否合温可领
    risk TEXT NOT NULL DEFAULT 'hold' CHECK(risk IN ('hold','clear','review')),
    notes TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'open'
        CHECK(status IN ('open','claimed','signed','stopped')),
    claimed_by TEXT,
    claimed_at INTEGER,
    signed_by TEXT,                     -- 签核人：原单可追溯
    signed_at INTEGER,
    overseen_by TEXT,
    stop_reason TEXT,
    created_at INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL DEFAULT 0,
    CHECK((signed_by IS NULL)=(signed_at IS NULL)),
    CHECK(status<>'signed' OR signed_at IS NOT NULL),
    CHECK(probe IS NULL OR evidence='probe')
);

CREATE INDEX gate_queue_pick
    ON gate_task(shift,status,eligible,last_departure DESC,deadline ASC,cargo_value DESC,priority ASC,ticket);
CREATE INDEX gate_task_vehicle ON gate_task(vehicle);
CREATE INDEX gate_task_lane_clock ON gate_task(lane,clock);
CREATE INDEX gate_task_shift_status ON gate_task(shift,status);

CREATE TABLE gate_reading(
    ticket TEXT NOT NULL REFERENCES gate_task(ticket),
    sequence INTEGER NOT NULL CHECK(sequence>0),
    observed INTEGER NOT NULL CHECK(observed>=0),
    arrived INTEGER NOT NULL CHECK(arrived>=0),
    source TEXT NOT NULL DEFAULT 'gate-thermometer',
    raw_reading REAL NOT NULL,
    unit TEXT NOT NULL,
    temp_c REAL,
    quarantine TEXT,
    PRIMARY KEY(ticket,sequence)
);

CREATE INDEX gate_reading_latest
    ON gate_reading(ticket,observed DESC,sequence DESC) WHERE quarantine IS NULL;

CREATE VIEW gate_queue AS
    SELECT t.ticket,t.vehicle,t.shift,t.lane,t.cargo,t.status,t.eligible,t.risk,
           t.temp_c,t.temp_quality,t.temp_source,t.last_departure,t.deadline,
           t.cargo_value,t.high_value,t.priority,t.signed_by,t.signed_at,
           l.min_c,l.max_c
    FROM gate_task t JOIN cold_lane l ON l.code=t.lane;
