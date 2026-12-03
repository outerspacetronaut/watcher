#!/usr/bin/env python3
"""No-model tests for observed work-item interruption semantics."""
import unittest
from codex_work_limit import WorkBudget, WorkLimit


def event(ident='action1',kind='command_execution',phase='item.started'):
    return {'type':phase,'item':{'id':ident,'type':kind}}


class BudgetTests(unittest.TestCase):
    def test_finite_positive_limit(self):
        for value in [True,0,-1,4097,1.5,None]:
            with self.subTest(value=value),self.assertRaises(ValueError):WorkBudget(value)

    def test_starts_updates_completions_count_once(self):
        budget=WorkBudget(3)
        for phase in ['item.started','item.updated','item.completed']:
            budget.observe(event(phase=phase))
        self.assertEqual(len(budget.items),1)
        budget.observe(event('action2','file_change'))
        with self.assertRaises(WorkLimit):budget.observe(event('action3','mcp_tool_call'))
        self.assertEqual(len(budget.items),3)

    def test_completed_only_and_new_tool_types_are_not_unmetered(self):
        budget=WorkBudget(2)
        budget.observe(event('a','future_tool','item.completed'))
        with self.assertRaises(WorkLimit):budget.observe(event('b','web_search'))

    def test_messages_reasoning_and_turn_metadata_do_not_consume_actions(self):
        budget=WorkBudget(1)
        for kind in ['agent_message','reasoning']:budget.observe(event(kind,kind))
        budget.observe({'type':'turn.completed'})
        self.assertFalse(budget.items)
        with self.assertRaises(WorkLimit):budget.observe(event())

    def test_missing_or_changed_item_identity_fails_closed(self):
        for value in [None,'','x'*257,'bad\0id']:
            with self.subTest(value=value),self.assertRaises(ValueError):WorkBudget(2).observe(event(value))
        budget=WorkBudget(3);budget.observe(event())
        with self.assertRaises(ValueError):budget.observe(event(kind='file_change'))
        with self.assertRaises(ValueError):budget.observe({'type':'item.started'})


if __name__=='__main__':unittest.main()
