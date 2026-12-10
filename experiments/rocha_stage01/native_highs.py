"""Native HiGHS adapter for the pinned SciPy distribution.

The matrix, objective and integrality are identical to scipy.optimize.milp.
Only the solver interface changes; no separate optimizer dependency.
"""
from types import SimpleNamespace
import numpy as np
from scipy.optimize._highspy import _core as highs
from scipy.optimize._highspy._core import cb


def solve_native(matrix, model, low, high, options, *, warm_start=None, on_incumbent=None):
    """Minimize the unchanged sparse model and report copied native incumbents."""
    solver = highs._Highs()
    def check(status, operation):
        if status != highs.HighsStatus.kOk:
            raise RuntimeError(f"Native HiGHS {operation}: {status}")
    check(solver.setOptionValue("output_flag", False), "output_flag")
    for key, value in options.items():
        check(solver.setOptionValue("mip_max_nodes" if key == "node_limit" else key, value), key)
    lp = highs.HighsLp()
    lp.num_col_, lp.num_row_ = len(low), len(model.row_lower)
    lp.col_cost_, lp.col_lower_, lp.col_upper_ = model.cost, low, high
    lp.row_lower_, lp.row_upper_ = model.row_lower, model.row_upper
    lp.integrality_ = [highs.HighsVarType.kInteger if i else highs.HighsVarType.kContinuous
                       for i in model.integral]
    sparse = highs.HighsSparseMatrix()
    sparse.format_ = highs.MatrixFormat.kColwise
    sparse.num_col_, sparse.num_row_ = lp.num_col_, lp.num_row_
    sparse.start_ = matrix.indptr.tolist()
    sparse.index_ = matrix.indices.tolist()
    sparse.value_ = matrix.data.tolist()
    lp.a_matrix_ = sparse
    check(solver.passModel(lp), "passModel")
    if warm_start:
        ids = np.array(list(warm_start), dtype=np.int32)
        values = np.array(list(warm_start.values()), dtype=np.float64)
        check(solver.setSolution(len(ids), ids, values), "sparse setSolution")
    if on_incumbent is not None:
        def callback(kind, message, data, control, unused):
            if kind != int(cb.kCallbackMipImprovingSolution):
                return
            # SciPy bindings may expose a pointer or a NumPy array. Never use
            # array truthiness; copy exactly the model column count while live.
            ptr = data.mip_solution
            if ptr is None:
                return
            if isinstance(ptr, np.ndarray):
                if ptr.size != lp.num_col_:
                    raise RuntimeError(f"Native incumbent length {ptr.size}, expected {lp.num_col_}")
                values = np.array(ptr, dtype=np.float64, copy=True).reshape(-1)
            else:
                values = np.fromiter((ptr[j] for j in range(lp.num_col_)),
                                     dtype=np.float64, count=lp.num_col_)
            on_incumbent(SimpleNamespace(x=values, fun=float(data.objective_function_value),
                # Improving-solution callbacks may precede a valid global dual bound.
                # In a local warm-start probe the first callback reported -1 while
                # the true minimum was -2. Do not certify a bound from this event.
                mip_dual_bound=None, mip_gap=None,
                status=1, message="Native HiGHS improving incumbent; global bound not certified"))
        check(solver.setCallback(callback, None), "setCallback")
        check(solver.startCallback(cb.kCallbackMipImprovingSolution), "startCallback")
    run_status = solver.run()
    status = solver.getModelStatus()
    info, solution = solver.getInfo(), solver.getSolution()
    codes = {highs.HighsModelStatus.kOptimal: 0, highs.HighsModelStatus.kInfeasible: 2,
             highs.HighsModelStatus.kUnbounded: 3, highs.HighsModelStatus.kTimeLimit: 1,
             highs.HighsModelStatus.kIterationLimit: 1, highs.HighsModelStatus.kSolutionLimit: 1,
             highs.HighsModelStatus.kInterrupt: 1}
    code = codes.get(status, 4)
    if run_status == highs.HighsStatus.kError:
        code = 4
    # HiGHS primal_solution_status=2 denotes feasible, not merely value_valid.
    feasible = solution.value_valid and int(info.primal_solution_status) == 2
    return SimpleNamespace(x=np.array(solution.col_value) if feasible else None,
        fun=float(info.objective_function_value) if feasible else None,
        mip_dual_bound=float(info.mip_dual_bound), mip_gap=float(info.mip_gap),
        status=code, message=solver.modelStatusToString(status))
