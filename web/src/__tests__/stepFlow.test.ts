import assert from 'node:assert/strict'
import {
  applyCustomStepOrder,
  deriveFlowKey,
  resolveStepAccess,
  type CustomFlowPref,
  type WizardStepDef,
} from '../lib/stepFlow'

export function checkStepFlowCases(): number {
  let passed = 0
  const baseSteps: WizardStepDef<'s1' | 's2' | 's3' | 's4'>[] = [
    { id: 's1', title: '选平台', done: false },
    { id: 's2', title: '校验凭据', done: false },
    { id: 's3', title: '可选配置', done: false, optional: true },
    { id: 's4', title: '确认入库', done: false },
  ]

  // Case 1: sequential mode locks steps after first undone required step
  {
    const res = resolveStepAccess(baseSteps, 'sequential')
    assert.equal(res[0].isUnlocked, true)
    assert.equal(res[1].isUnlocked, false)
    assert.equal(res[2].isUnlocked, false)
    assert.equal(res[3].isUnlocked, false)
    assert.ok(res[1].effectiveLockReason.includes('第 1 步'))
    passed++
  }

  // Case 2: optional step does not block subsequent step when prior required steps are done
  {
    const steps: WizardStepDef<'s1' | 's2' | 's3' | 's4'>[] = [
      { id: 's1', title: '选平台', done: true },
      { id: 's2', title: '校验凭据', done: true },
      { id: 's3', title: '可选配置', done: false, optional: true },
      { id: 's4', title: '确认入库', done: false },
    ]
    const res = resolveStepAccess(steps, 'sequential')
    assert.equal(res[0].isUnlocked, true)
    assert.equal(res[1].isUnlocked, true)
    assert.equal(res[2].isUnlocked, true)
    assert.equal(res[3].isUnlocked, true)
    assert.equal(res[3].preconditionsMet, true)
    passed++
  }

  // Case 3: custom mode unlocks every step while still tracking preconditionsMet
  {
    const res = resolveStepAccess(baseSteps, 'custom')
    assert.deepEqual(
      res.map((r) => r.isUnlocked),
      [true, true, true, true],
    )
    assert.equal(res[0].preconditionsMet, true)
    assert.equal(res[1].preconditionsMet, false)
    assert.equal(res[3].preconditionsMet, false)
    passed++
  }

  // Case 4: explicit unlocked=false is enforced in sequential mode, bypassed in custom mode
  {
    const strict: WizardStepDef<'a' | 'b'>[] = [
      { id: 'a', title: 'A', done: false, unlocked: true },
      { id: 'b', title: 'B', done: true, unlocked: false, lockReason: '需先完成 A' },
    ]
    const seq = resolveStepAccess(strict, 'sequential')
    assert.equal(seq[1].isUnlocked, false)
    assert.equal(seq[1].effectiveLockReason, '需先完成 A')
    const cust = resolveStepAccess(strict, 'custom')
    assert.equal(cust[1].isUnlocked, true)
    passed++
  }

  // Case 5: applyCustomStepOrder ignores custom order & hidden in sequential mode
  {
    const pref: CustomFlowPref = { mode: 'sequential', order: ['s4', 's2', 's1', 's3'], hidden: ['s3'] }
    const out = applyCustomStepOrder(baseSteps, pref, 's1')
    assert.deepEqual(
      out.map((s) => s.id),
      ['s1', 's2', 's3', 's4'],
    )
    passed++
  }

  // Case 6: applyCustomStepOrder reorders steps & hides optional steps in custom mode
  {
    const pref: CustomFlowPref = { mode: 'custom', order: ['s4', 's2', 's1', 's3'], hidden: ['s3'] }
    const out = applyCustomStepOrder(baseSteps, pref, 's1')
    assert.deepEqual(
      out.map((s) => s.id),
      ['s4', 's2', 's1'],
    )
    passed++
  }

  // Case 7: applyCustomStepOrder NEVER hides required steps or the currently active optional step
  {
    const pref: CustomFlowPref = { mode: 'custom', order: [], hidden: ['s1', 's2', 's3', 's4'] }
    const outWhenS1 = applyCustomStepOrder(baseSteps, pref, 's1')
    assert.deepEqual(
      outWhenS1.map((s) => s.id),
      ['s1', 's2', 's4'],
    )
    const outWhenS3 = applyCustomStepOrder(baseSteps, pref, 's3')
    assert.deepEqual(
      outWhenS3.map((s) => s.id),
      ['s1', 's2', 's3', 's4'],
    )
    passed++
  }

  // Case 8: deriveFlowKey uses explicitKey when provided and deterministic auto key otherwise
  {
    assert.equal(deriveFlowKey(baseSteps, 'login.douyin_qr'), 'login.douyin_qr')
    assert.equal(deriveFlowKey(baseSteps), 'auto:s1|s2|s3|s4')
    passed++
  }

  return passed
}
