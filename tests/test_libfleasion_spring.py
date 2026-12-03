"""Check libfleasion's spring against values from Fleasion's former Python solver."""

from __future__ import annotations

import pickle
from copy import copy, deepcopy
from inspect import ismethoddescriptor
from math import inf, nan
from unittest import TestCase

from libfleasion.spring import (
    DEFAULT_PRECISION,
    UNIT_PRECISION,
    Spring,
    SpringState,
    SpringTuning,
)


class TestSpring(TestCase):
    def test_extension_type(self) -> None:
        self.assertTrue(ismethoddescriptor(Spring.evaluate))
        self.assertTrue(ismethoddescriptor(Spring.rebase))
        self.assertTrue(ismethoddescriptor(Spring.at_rest))
        for cls in (Spring, SpringState, SpringTuning):
            self.assertEqual(cls.__module__, 'libfleasion.spring')

    def test_motion(self) -> None:
        cases = (
            (0.4, -3.3006983375434986, -74.29227901913615),
            (1.0, -1.0800779385619712, -42.42262169822022),
            (1.6, 0.09621268427176966, -29.241733855040323),
        )
        for damping, position, velocity in cases:
            with self.subTest(damping=damping):
                spring = Spring(position=3.5, tuning=SpringTuning(damping, 12.0))
                spring.target = -7.0
                spring.rebase(SpringState(position=3.5, velocity=2.25))
                state = spring.evaluate(elapsed=0.125)
                self.assertAlmostEqual(state.position, position)
                self.assertAlmostEqual(state.velocity, velocity)
                self.assertEqual(spring.position_at(0.125), state.position)

                # Reversing keeps the current position and velocity
                spring.rebase(state)
                spring.target = 100.0
                spring.tuning = SpringTuning(damping=1.0, speed=18.0)
                self.assertEqual(spring.start, state)
                self.assertAlmostEqual(spring.evaluate(0.0).position, state.position)

    def test_defaults(self) -> None:
        spring = Spring()
        self.assertEqual(spring.target, 0.0)
        self.assertEqual(spring.tuning, SpringTuning(1.0, 1.0))
        self.assertEqual(spring.precision, DEFAULT_PRECISION)
        self.assertEqual(spring.evaluate(0.5), SpringState(0.0, 0.0))

    def test_rest_boundaries(self) -> None:
        spring = Spring()
        spring.target = 8.0
        self.assertTrue(spring.at_rest(state=SpringState(7.51, -0.99)))
        self.assertFalse(spring.at_rest(SpringState(7.5, 0.0)))
        self.assertFalse(spring.at_rest(SpringState(8.0, -1.0)))

    def test_tuples(self) -> None:
        spring = Spring(tuning=(0.6, 20.0))
        self.assertEqual(spring.tuning, SpringTuning(0.6, 20.0))
        spring.tuning = (1.1, 18.0)
        self.assertIsInstance(spring.tuning, SpringTuning)
        spring.target = 8.0
        spring.rebase((2.0, -5.0))
        self.assertEqual(spring.start, SpringState(2.0, -5.0))
        self.assertTrue(spring.at_rest((7.9, 0.5)))
        with self.assertRaises(ValueError):
            spring.at_rest((1.0, 2.0, 3.0))  # pyright: ignore[reportArgumentType]
        with self.assertRaises(TypeError):
            spring.tuning = 'fast'  # pyright: ignore[reportAttributeAccessIssue]

    def test_numerical_errors(self) -> None:
        spring = Spring(tuning=(1.0, 0.0))
        with self.assertRaises(ZeroDivisionError):
            spring.evaluate(1.0)
        with self.assertRaises(ZeroDivisionError):
            spring.position_at(1.0)
        spring.tuning = (1.0, 1.0)
        with self.assertRaises(OverflowError):
            spring.evaluate(-1000.0)
        spring.tuning = (0.5, 1.0)
        with self.assertRaises(ValueError):
            spring.evaluate(inf)

    def test_copy_and_pickle(self) -> None:
        spring = Spring.unit(3.0, (0.6, 20.0))
        spring.rebase((2.0, -5.0))
        spring.target = 10.0
        for duplicate in (copy(spring), deepcopy(spring), pickle.loads(pickle.dumps(spring))):
            with self.subTest(duplicate=duplicate):
                self.assertIsNot(duplicate, spring)
                self.assertEqual(duplicate.evaluate(0.1), spring.evaluate(0.1))
                self.assertEqual(duplicate.precision, UNIT_PRECISION)
        duplicate = copy(spring)
        duplicate.target = 20.0
        self.assertEqual(spring.target, 10.0)


class TestPrecision(TestCase):
    def test_unit(self) -> None:
        spring = Spring.unit(0.0, (1.1, 18.0))
        self.assertIs(type(spring), Spring)
        self.assertEqual(spring.precision, UNIT_PRECISION)
        spring.target = 1.0
        # The default precision stops the same move 9% short
        state = spring.evaluate(0.26)
        self.assertLess(state.position, 0.92)
        self.assertFalse(spring.at_rest(state))
        coarse = Spring(0.0, (1.1, 18.0))
        coarse.target = 1.0
        self.assertTrue(coarse.at_rest(state))

    def test_validation(self) -> None:
        spring = Spring()
        for invalid in (0.0, -1.0, nan):
            with self.subTest(precision=invalid):
                with self.assertRaises(ValueError):
                    Spring(precision=invalid)
                with self.assertRaises(ValueError):
                    spring.precision = invalid
        self.assertEqual(spring.precision, DEFAULT_PRECISION)
        spring.precision = 0.25
        self.assertEqual(spring.precision, 0.25)


class TestValues(TestCase):
    def test_fields(self) -> None:
        state = SpringState(velocity=-2.0, position=1.5)
        self.assertEqual((state.position, state.velocity), (1.5, -2.0))
        self.assertEqual(repr(state), 'SpringState(position=1.5, velocity=-2.0)')
        tuning = SpringTuning(speed=18.0, damping=1.1)
        self.assertEqual(repr(tuning), 'SpringTuning(damping=1.1, speed=18.0)')
        with self.assertRaises(AttributeError):
            state.position = 0.0  # pyright: ignore[reportAttributeAccessIssue]

    def test_equality(self) -> None:
        self.assertEqual(SpringState(1.5, -2.0), SpringState(1.5, -2.0))
        self.assertNotEqual(SpringState(1.5, -2.0), SpringState(1.5, 2.0))
        self.assertNotEqual(SpringState(1.5, -2.0), (1.5, -2.0))
        with self.assertRaises(TypeError):
            hash(SpringState(1.5, -2.0))

    def test_copy_and_pickle(self) -> None:
        for value in (SpringState(1.5, -2.0), SpringTuning(1.1, 18.0)):
            for duplicate in (copy(value), deepcopy(value), pickle.loads(pickle.dumps(value))):
                with self.subTest(value=value):
                    self.assertEqual(duplicate, value)


class TestApproximateDuration(TestCase):
    def test_never_early(self) -> None:
        for spring in (
            Spring(0.0, SpringTuning(1.1, 18.0)),
            Spring.unit(0.0, SpringTuning(0.65, 13.0)),
            Spring.unit(0.0, SpringTuning(1.0, 18.0)),
        ):
            spring.target = 1.0 if spring.precision == UNIT_PRECISION else 100.0
            spring.rebase((0.0, -3.0))
            duration = spring.approximate_duration()
            with self.subTest(spring=spring, duration=duration):
                self.assertGreater(duration, 0.0)
                for step in range(200):
                    self.assertTrue(spring.at_rest(spring.evaluate(duration + step / 100)))
                self.assertFalse(spring.at_rest(spring.evaluate(duration - 0.2)))

    def test_edges(self) -> None:
        spring = Spring(5.0, SpringTuning(1.1, 18.0))
        self.assertEqual(spring.approximate_duration(), 0.0)
        spring.target = 6.0
        spring.tuning = SpringTuning(0.0, 18.0)
        self.assertEqual(spring.approximate_duration(), inf)
