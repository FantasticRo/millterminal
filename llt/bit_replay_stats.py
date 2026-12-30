import math

def wilson(k: int, n: int) -> list[float]:
    """
    Calculates the Wilson confidence interval for a proportion.
    
    Args:
        k: Number of successes.
        n: Total number of trials.
        
    Returns:
        A list of two floats [lower_bound, upper_bound] rounded to 3 decimal places.
    """
    if n == 0:
        return [0.0, 0.0]
    
    z = 1.96
    p = k / n
    d = 1 + z**2 / n
    c = (p + z**2 / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z**2 / (4 * n**2)) / d
    
    lower = max(0.0, c - h)
    upper = min(1.0, c + h)
    
    return [round(lower, 3), round(upper, 3)]

def summarize(rows: list[dict]) -> dict:
    """
    Summarizes replay statistics for A/B/C comparison.
    
    Args:
        rows: List of dictionaries containing "arm", "case", "held_out", 
              "outcome", "attempts", "repeat".
              
    Returns:
        A dictionary containing "excluded" count and "arms" dictionary.
    """
    excluded_count = 0
    arms_data = {}
    
    # Filter rows for held_out == True
    held_out_rows = [r for r in rows if r.get("held_out") is True]
    # Count rows where held_out is False
    excluded_count = len([r for r in rows if r.get("held_out") is False])
    
    # Group data by arm
    arm_groups = {}
    for r in held_out_rows:
        arm = r["arm"]
        if arm not in arm_groups:
            arm_groups[arm] = []
        arm_groups[arm].append(r)
        
    # Sort arms alphabetically
    sorted_arms = sorted(arm_groups.keys())
    
    for arm in sorted_arms:
        group = arm_groups[arm]
        n = len(group)
        passed = sum(1 for r in group if r["outcome"] == "pass")
        pass_rate = round(passed / n, 3)
        pass_ci = wilson(passed, n)
        
        repeats = sum(1 for r in group if r.get("repeat") is True)
        
        passed_attempts = [r["attempts"] for r in group if r["outcome"] == "pass"]
        mean_attempts_to_pass = None
        if passed_attempts:
            mean_attempts_to_pass = round(sum(passed_attempts) / len(passed_attempts), 2)
            
        non_pass_types = {"fail", "timeout", "empty", "error"}
        non_pass_counts = {nt: 0 for nt in non_pass_types}
        for r in group:
            if r["outcome"] in non_pass_types:
                non_pass_counts[r["outcome"]] += 1
                
        arms_data[arm] = {
            "n": n,
            "passed": passed,
            "pass_rate": pass_rate,
            "pass_ci": pass_ci,
            "repeats": repeats,
            "mean_attempts_to_pass": mean_attempts_to_pass,
            "non_pass": non_pass_counts
        }
        
    return {
        "excluded": excluded_count,
        "arms": arms_data
    }

def verdict(s: dict) -> dict:
    """
    Determines the verdict based on summarized statistics.
    
    Args:
        s: The dictionary returned by summarize.
        
    Returns:
        A dictionary with "benefit" (bool) and "reason" (str).
    """
    arms = s.get("arms", {})
    
    # Check if B or C is missing
    if "B" not in arms or "C" not in arms:
        return {"benefit": False, "reason": "missing arm B or C"}
    
    b = arms["B"]
    c = arms["C"]
    
    # Check if C repeats fewer targeted failures
    if not (c["repeats"] < b["repeats"]):
        return {"benefit": False, "reason": "C does not repeat fewer targeted failures"}
    
    # Check if C completes fewer cases
    if c["pass_rate"] < b["pass_rate"]:
        return {"benefit": False, "reason": "C completes fewer cases"}
    
    # Check if C needs more attempts to pass
    # B mean not None and (C mean None or C mean > B mean)
    b_mean = b["mean_attempts_to_pass"]
    c_mean = c["mean_attempts_to_pass"]
    
    if b_mean is not None and (c_mean is None or c_mean > b_mean):
        return {"benefit": False, "reason": "C needs more attempts to pass"}
    
    return {"benefit": True, "reason": "C repeats fewer targeted failures without losing completion"}
