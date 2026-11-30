import numpy as np
import xacro
import xml.etree.ElementTree as ET
from scipy.optimize import least_squares
from scipy.spatial.transform import Rotation

def load_kinematic_chain(urdf_path):
    """Load the ordered world-to-end-effector joint chain from urdf file."""
    #root = ET.parse(urdf_path).getroot()
    #root = xacro.process_file(urdf_path).documentElement
    root = ET.fromstring(xacro.process_file(urdf_path).toxml())

    joints_by_child = {}

    for joint in root.findall("joint"):
        child = joint.find("child").get("link")
        joints_by_child[child] = joint

    chain = []
    link = "tool_link"

    while link != "world":
        if link not in joints_by_child:
            raise ValueError(f"No joint connects {link} toward world")

        joint = joints_by_child[link]
        chain.append(joint)
        link = joint.find("parent").get("link")

    return list(reversed(chain))


def get_joint_limits(kinematic_chain):
    lower, upper = [], []

    for joint in kinematic_chain:
        if joint.get("type") != "revolute":
            continue

        limit = joint.find("limit")

        if limit is None:
            raise ValueError(f"Missing limits for {joint.get('name')}")

        lower.append(float(limit.get("lower")))
        upper.append(float(limit.get("upper")))

    return np.array(lower), np.array(upper)
###############################################################################
def skew(v):
    x, y, z = v

    return np.array([
        [0, -z, y],
        [z, 0, -x],
        [-y, x, 0]
    ])


def inverse_left_jacobian(phi):
    """Calculate the inverse left Jacobian of SO(3)."""
    theta = np.linalg.norm(phi)

    S = skew(phi)
    I = np.eye(3)

    # Small-angle approximation to avoid numerical instability
    if theta < 1e-4:
        return I - 0.5 * S + (1.0 / 12.0) * (S @ S)

    a = (1.0 / theta**2 - 1.0 / (2.0 * theta * np.tan(theta / 2.0)))

    return I - 0.5 * S + a * (S @ S)


def jacobian(q, kinematic_chain):
    J = []
    # End-effector position in world frame
    T_e = forward_kinematics(q, kinematic_chain)
    p_e = T_e[:3, 3]
    
    for joint in kinematic_chain:
        if joint.get("type") not in ("revolute", "continuous"):
            continue

        # Transformation from world to joint's child link(p_i_list)
        child_link = joint.find("child").get("link")
        T_i = forward_kinematics(q, kinematic_chain, child_link)
        p_i = T_i[:3, 3]

        # Joint rotation axis from URDF (a_i_list)
        axis_element = joint.find("axis")
        axis = np.array([1.0, 0.0, 0.0])

        if axis_element is not None:
            axis = np.fromstring(axis_element.get("xyz", "1 0 0"), sep=" ")

        axis = axis / np.linalg.norm(axis)

        # Convert joint axis to world frame
        a_i = T_i[:3, :3] @ axis

        # Linear and angular Jacobian components
        J_v = np.cross(a_i, p_e - p_i)
        J_w = a_i

        J.append(np.concatenate((J_v, J_w)))

    return np.column_stack(J)


def make_transform(xyz, rpy):
    """Create a 4x4 transformation from URDF xyz and rpy."""
    roll, pitch, yaw = rpy

    cr, sr = np.cos(roll), np.sin(roll)
    cp, sp = np.cos(pitch), np.sin(pitch)
    cy, sy = np.cos(yaw), np.sin(yaw)

    Rx = np.array([
        [1, 0, 0],
        [0, cr, -sr],
        [0, sr, cr]
    ])

    Ry = np.array([
        [cp, 0, sp],
        [0, 1, 0],
        [-sp, 0, cp]
    ])

    Rz = np.array([
        [cy, -sy, 0],
        [sy, cy, 0],
        [0, 0, 1]
    ])

    T = np.eye(4)
    T[:3, :3] = Rz @ Ry @ Rx
    T[:3, 3] = xyz

    return T


def axis_rotation(axis, angle):
        """Create a 4x4 rotation about an arbitrary joint axis,
           in other words, considering the rotation axis of the joint,
           and how much that joint is rotated, return a corresponding 
           transformation in se(3) (rodrigues formula)"""
        axis = np.asarray(axis, dtype=float)
        axis = axis / np.linalg.norm(axis)

        x, y, z = axis
        c = np.cos(angle)
        s = np.sin(angle)
        v = 1 - c

        R = np.array([
            [c + x*x*v, x*y*v - z*s, x*z*v + y*s],
            [y*x*v + z*s, c + y*y*v, y*z*v - x*s],
            [z*x*v - y*s, z*y*v + x*s, c + z*z*v]
        ])

        T = np.eye(4)
        T[:3, :3] = R

        return T


def forward_kinematics(q, kinematic_chain, frame="tool_link"):
    """Calculate world-to-<frame> transform for joint angles q."""
    T = np.eye(4)
    angle_index = 0

    if frame == "world":
        return T

    for joint in kinematic_chain:
        origin = joint.find("origin")

        xyz = np.zeros(3)
        rpy = np.zeros(3)

        if origin is not None:
            xyz = np.fromstring(origin.get("xyz", "0 0 0"), sep=" ")
            rpy = np.fromstring(origin.get("rpy", "0 0 0"), sep=" ")

        T = T @ make_transform(xyz, rpy)

        joint_type = joint.get("type")

        if joint_type in ("revolute", "continuous"):
            axis_element = joint.find("axis")
            axis = np.array([1.0, 0.0, 0.0])

            if axis_element is not None:
                axis = np.fromstring(axis_element.get("xyz", "1 0 0"), sep=" ")

            T = T @ axis_rotation(axis, q[angle_index])
            angle_index += 1

        elif joint_type != "fixed":
            raise NotImplementedError(f"Unsupported joint type: {joint_type}")

        # Stop once we reach the requested child link
        child_link = joint.find("child").get("link")

        if child_link == frame:
            return T

    raise ValueError(f"Frame '{frame}' not found in kinematic chain")


# uses classical numerical IK algorithm:
# residual : e = p_{desired}-p_{curr} 
# halting criteria: |p_{desired}-p_{curr}|<threshold
# q_{n+1}=q_n+J(q_n)^{-1}*(e) 
# pseudoinverse if non invertible jacobian 
# issues: poor performance if solution estimates angles not reachable by motors
#         difficult to apply constraints, only position no orientation
def inverse_kinematics_position_old(q_curr, p_desired, kinematic_chain, alpha, 
                                    tolerance=.001, max_iterations=1000):
    q = np.array(q_curr, dtype=float)

    for i in range(max_iterations):
        p_curr = forward_kinematics(q, kinematic_chain)[:3, 3]
        p_err = p_desired - p_curr
        if np.linalg.norm(p_err) < tolerance:
            print(f"IK converged after {i} iterations")
            return q

        J = jacobian(q, kinematic_chain)
        J_v = J[:3, :]
        delta_q = np.linalg.pinv(J_v) @ p_err
        q = q + alpha * delta_q

    print("IK failed to converge")
    return None


# position only
# Uses the Trust Region Reflective (TRF) algorithm with a Gauss-Newton
# approximation to minimize nonlinear least-squares residuals by
# iteratively solving linearized subproblems while respecting joint limits. 
def inverse_kinematics_position(q_curr,p_desired,kinematic_chain,lower_limits,
                                upper_limits,tolerance=0.001,max_iterations=1000):
    q_curr = np.asarray(q_curr, dtype=float)
    p_desired = np.asarray(p_desired, dtype=float)
    lower = np.asarray(lower_limits, dtype=float)
    upper = np.asarray(upper_limits, dtype=float)

    if not (q_curr.shape == lower.shape == upper.shape and np.all(lower < upper)):
        raise ValueError("Invalid IK joint bounds")

    # Initial guess must be inside the joint limits.
    q0 = np.clip(q_curr, lower, upper)

    def residual(q):
        T = forward_kinematics(q, kinematic_chain)
        p_curr = T[:3, 3]
        return p_curr - p_desired

    def jac(q):
        J = jacobian(q, kinematic_chain)
        return J[:3, :]

    result = least_squares(residual,x0=q0,jac=jac,bounds=(lower, upper),
                           method="trf",max_nfev=max_iterations,ftol=1e-10,
                           xtol=1e-10,gtol=1e-10)

    error = np.linalg.norm(residual(result.x))
    print(f"IK final position error: {error * 1000:.3f} mm")

    if error < tolerance:
        return result.x

    return None


def inverse_kinematics_pose(q_curr,p_desired,R_desired,kinematic_chain,
                            lower_limits,upper_limits,position_tolerance=0.001,
                            orientation_tolerance=0.01,orientation_weight=0.1,
                            max_iterations=1000):
    q0 = np.clip(q_curr, lower_limits, upper_limits)

    def residual(q):
        T = forward_kinematics(q, kinematic_chain)
        p_current = T[:3, 3]
        R_current = T[:3, :3]
        r_position = p_current - p_desired
        R_error = R_current @ R_desired.T
        r_orientation = Rotation.from_matrix(R_error).as_rotvec()
        return np.concatenate([r_position,orientation_weight * r_orientation])

    def jac(q):
        T = forward_kinematics(q, kinematic_chain)
        
        R_current = T[:3, :3]
        R_error = R_current @ R_desired.T
        phi = Rotation.from_matrix(R_error).as_rotvec()

        J = jacobian(q, kinematic_chain)

        J_v = J[:3, :] #velocity jacobian 
        J_w = J[3:, :] #angular jacobian

        # Convert angular velocity Jacobian into
        # rotation vector residual Jacobian
        J_orientation = inverse_left_jacobian(phi) @ J_w

        return np.vstack([J_v,orientation_weight * J_orientation])

    #you can also change to jac="2-point"
    result = least_squares(residual, x0=q0, jac=jac,
                           bounds=(lower_limits, upper_limits), method="trf",
                           max_nfev=max_iterations, ftol=1e-10, xtol=1e-10,
                           gtol=1e-10)

    r_final = residual(result.x)

    position_error = np.linalg.norm(r_final[:3])

    orientation_error = (np.linalg.norm(r_final[3:]) / orientation_weight)

    print(f"Position error: {position_error * 1000:.3f} mm")
    print(f"Orientation error: {orientation_error:.5f} rad")

    if (position_error < position_tolerance
        and orientation_error < orientation_tolerance):
        return result.x

    return None