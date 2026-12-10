"""Flow-style gating engine matching Celigo GATE Tab (Chapter 8, Pages 105-137)."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Sequence, Set, Tuple
import numpy as np
from matplotlib.path import Path as MplPath

from openceligo.core.models import (
  ClassificationSettings,
  GateSpec,
  PlotSpec,
  PopulationSpec,
)


def evaluate_gate_masks(
  gate: GateSpec,
  plot: PlotSpec,
  objects: List[Dict[str, Any]],
  source_indices: Set[int],
) -> Dict[str, Set[int]]:
  """Evaluate one gate (splitter, range, quadrant, rectangle, ellipse, polygon) over source_indices."""
  idxs = sorted(source_indices)
  if not idxs:
    return {pid: set() for pid in gate.output_population_ids}

  x_vals = np.array([float(objects[i].get(plot.x_param, 0.0)) for i in idxs], dtype=np.float64)
  y_vals = (
    np.array([float(objects[i].get(plot.y_param, 0.0)) for i in idxs], dtype=np.float64)
    if plot.y_param
    else np.zeros_like(x_vals)
  )

  p = gate.params
  out: Dict[str, Set[int]] = {}

  if gate.gate_type == "range":
    lo = float(p.get("x_min", -1e12))
    hi = float(p.get("x_max", 1e12))
    pid = gate.output_population_ids[0]
    out[pid] = {idxs[k] for k in range(len(idxs)) if lo <= x_vals[k] <= hi}

  elif gate.gate_type == "splitter":
    splits = sorted(float(v) for v in p.get("splitters", []))
    bounds = [-math_inf()] + splits + [math_inf()]
    for b_idx, pid in enumerate(gate.output_population_ids):
      lo, hi = bounds[b_idx], bounds[b_idx + 1]
      out[pid] = {idxs[k] for k in range(len(idxs)) if lo <= x_vals[k] < hi}

  elif gate.gate_type == "quadrant":
    qx = float(p.get("x", 0.0))
    qy = float(p.get("y", 0.0))
    # Order: UL, UR, LL, LR (matching Figure 165 / Page 118)
    ul, ur, ll, lr = (gate.output_population_ids + ["", "", "", ""])[:4]
    out[ul] = {idxs[k] for k in range(len(idxs)) if x_vals[k] < qx and y_vals[k] >= qy}
    out[ur] = {idxs[k] for k in range(len(idxs)) if x_vals[k] >= qx and y_vals[k] >= qy}
    out[ll] = {idxs[k] for k in range(len(idxs)) if x_vals[k] < qx and y_vals[k] < qy}
    out[lr] = {idxs[k] for k in range(len(idxs)) if x_vals[k] >= qx and y_vals[k] < qy}

  elif gate.gate_type == "rectangle":
    x0, x1 = sorted((float(p.get("x_min", 0.0)), float(p.get("x_max", 1.0))))
    y0, y1 = sorted((float(p.get("y_min", 0.0)), float(p.get("y_max", 1.0))))
    pid = gate.output_population_ids[0]
    out[pid] = {idxs[k] for k in range(len(idxs)) if x0 <= x_vals[k] <= x1 and y0 <= y_vals[k] <= y1}

  elif gate.gate_type == "ellipse":
    x0, x1 = sorted((float(p.get("x_min", 0.0)), float(p.get("x_max", 1.0))))
    y0, y1 = sorted((float(p.get("y_min", 0.0)), float(p.get("y_max", 1.0))))
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    rx, ry = max(1e-9, (x1 - x0) / 2.0), max(1e-9, (y1 - y0) / 2.0)
    pid = gate.output_population_ids[0]
    out[pid] = {
      idxs[k]
      for k in range(len(idxs))
      if (((x_vals[k] - cx) / rx) ** 2 + ((y_vals[k] - cy) / ry) ** 2) <= 1.0
    }

  elif gate.gate_type == "polygon":
    verts = p.get("vertices", [])
    pid = gate.output_population_ids[0]
    if len(verts) < 3:
      out[pid] = set()
    else:
      path = MplPath(np.asarray(verts, dtype=np.float64))
      pts = np.column_stack([x_vals, y_vals])
      inside = path.contains_points(pts)
      out[pid] = {idxs[k] for k in range(len(idxs)) if inside[k]}

  return out


def math_inf() -> float:
  return float("inf")


def evaluate_logical_expression(
  expr: str,
  pop_sets: Dict[str, Set[int]],
  all_indices: Set[int],
) -> Set[int]:
  """Parse and evaluate Celigo logical population syntax (AND, OR, XOR, NOT, parentheses)."""
  tokens = re.findall(r"\(|\)|\bAND\b|\bOR\b|\bXOR\b|\bNOT\b|[^()\s]+", expr, flags=re.IGNORECASE)
  # Reconstruct population names that contain spaces (e.g. "Pop 1 AND Pop 2")
  merged: List[str] = []
  buf: List[str] = []
  ops = {"AND", "OR", "XOR", "NOT", "(", ")"}
  for tok in tokens:
    up = tok.upper()
    if up in ops:
      if buf:
        merged.append(" ".join(buf))
        buf.clear()
      merged.append(up)
    else:
      buf.append(tok)
  if buf:
    merged.append(" ".join(buf))

  pos = [0]

  def peek() -> str:
    return merged[pos[0]] if pos[0] < len(merged) else ""

  def consume() -> str:
    t = merged[pos[0]]
    pos[0] += 1
    return t

  def parse_or() -> Set[int]:
    left = parse_xor()
    while peek() == "OR":
      consume()
      left = left | parse_xor()
    return left

  def parse_xor() -> Set[int]:
    left = parse_and()
    while peek() == "XOR":
      consume()
      left = left ^ parse_and()
    return left

  def parse_and() -> Set[int]:
    left = parse_not()
    while peek() == "AND":
      consume()
      left = left & parse_not()
    return left

  def parse_not() -> Set[int]:
    if peek() == "NOT":
      consume()
      return all_indices - parse_not()
    return parse_atom()

  def parse_atom() -> Set[int]:
    t = peek()
    if t == "(":
      consume()
      val = parse_or()
      if peek() == ")":
        consume()
      return val
    name = consume()
    return set(pop_sets.get(name, set()))

  if not merged:
    return set()
  return parse_or()


def evaluate_classification(
  settings: ClassificationSettings,
  objects: List[Dict[str, Any]],
) -> Tuple[Dict[str, Set[int]], Dict[str, Set[int]], Dict[str, Any]]:
  """Evaluate all plots, gates, logical populations, and classes for one well's objects."""
  all_indices = set(range(len(objects)))
  pop_sets: Dict[str, Set[int]] = {"ALL": set(all_indices)}
  plot_map = {p.plot_id: p for p in settings.plots}

  # Topological multi-pass evaluation so dependent plots and logical populations resolve cleanly
  for _ in range(max(2, len(settings.gates) + len(settings.populations))):
    for g in settings.gates:
      plot = plot_map.get(g.plot_id)
      if plot is None:
        continue
      src = pop_sets.get(plot.source_population_id, all_indices)
      res = evaluate_gate_masks(g, plot, objects, src)
      pop_sets.update(res)
    for pid, pop in settings.populations.items():
      if pop.is_logical and pop.logical_expression:
        pop_sets[pid] = evaluate_logical_expression(pop.logical_expression, pop_sets, all_indices)

  # Map class name -> member object indices
  class_sets: Dict[str, Set[int]] = {}
  for pid, pop in settings.populations.items():
    members = pop_sets.get(pid, set())
    for cname in pop.assigned_classes:
      class_sets.setdefault(cname, set()).update(members)

  # Compute well-level class counts & percentages (Section 8.15 Scan Area Results)
  total = len(objects)
  class_metrics: Dict[str, Any] = {}
  for cname, members in class_sets.items():
    cnt = len(members)
    class_metrics[f"{cname} Count"] = cnt
    class_metrics[f"% {cname}"] = round((cnt / total * 100.0) if total else 0.0, 2)
  return pop_sets, class_sets, class_metrics


def population_statistics(
  objects: List[Dict[str, Any]],
  member_indices: Set[int],
) -> List[Dict[str, Any]]:
  """Compute Average, Std Dev, Min, Max per parameter (Figure 171 / Page 123)."""
  if not objects or not member_indices:
    return []
  numeric_keys = [
    k for k, v in objects[0].items()
    if isinstance(v, (int, float)) and not isinstance(v, bool) and k != "Object ID"
  ]
  rows: List[Dict[str, Any]] = []
  subset = [objects[i] for i in sorted(member_indices)]
  for k in numeric_keys:
    vals = np.array([float(o.get(k, 0.0)) for o in subset], dtype=np.float64)
    rows.append(
      {
        "Name": k,
        "Average": round(float(np.mean(vals)), 3),
        "Std Dev": round(float(np.std(vals)), 3),
        "Min": round(float(np.min(vals)), 3),
        "Max": round(float(np.max(vals)), 3),
      }
    )
  return rows
