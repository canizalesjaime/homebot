import math
import time
import sys

import rclpy
from rclpy.node import Node
from rclpy.action import ActionClient

from robot_interfaces.srv import CalculateIK
from robot_interfaces.action import MoveArm


class ArmTeleopNode(Node):
    def __init__(self):
        super().__init__('arm_teleop_node')

        self.ik_client = self.create_client(CalculateIK, 'calculate_ik')

        self.move_client = ActionClient(self, MoveArm, 'move_arm')

        while not self.ik_client.wait_for_service(timeout_sec=1.0):
            self.get_logger().info('Waiting for IK service...')

        while not self.move_client.wait_for_server(timeout_sec=1.0):
            self.get_logger().info('Waiting for MoveArm action server...')


    def move_to_position(self,x,y,z,roll,pitch,yaw):
        request = CalculateIK.Request()
        request.x = x
        request.y = y
        request.z = z

        request.roll = roll
        request.pitch = pitch
        request.yaw = yaw

        future = self.ik_client.call_async(request)
        rclpy.spin_until_future_complete(self, future)

        response = future.result()

        if response is None:
            self.get_logger().error(f'IK service failed: {future.exception()}')
            return

        if not response.success:
            self.get_logger().error(response.message)
            return

        angles_deg = [round(math.degrees(q))for q in response.joint_angles]
        print("IK solution (degrees):", angles_deg)
        self.move(angles_deg)


    def move(self, angles_deg):
        if len(angles_deg) != 6:
            self.get_logger().error("Expected 6 joint angles")
            return

        if any(not math.isfinite(angle) or angle < 10 or angle > 170 for angle in angles_deg):
            self.get_logger().error("Servo angles must be between 10 and 170 degrees")
            return

        goal = MoveArm.Goal()
        goal.angles = angles_deg

        send_future = self.move_client.send_goal_async(goal,
            feedback_callback=self.feedback_callback)

        rclpy.spin_until_future_complete(self, send_future)

        goal_handle = send_future.result()

        if goal_handle is None:
            self.get_logger().error(f"Action goal failed: {send_future.exception()}")
            return

        if not goal_handle.accepted:
            self.get_logger().error("Movement goal rejected")
            return

        print("Movement goal accepted")

        result_future = goal_handle.get_result_async()
        rclpy.spin_until_future_complete(self, result_future)

        result_response = result_future.result()

        if result_response is None:
            self.get_logger().error(f"Movement failed: {result_future.exception()}")
            return

        result = result_response.result

        print("Success:", result.success)
        print("Message:", result.message)


    def feedback_callback(self, feedback_msg):
        progress = feedback_msg.feedback.progress
        print(f"Movement progress: {progress:.1f}%")


def main(args=None):
    rclpy.init(args=args)
    node = ArmTeleopNode()

    try:
        args=sys.argv[1:]
        if not args:
            mode=input("Enter FK or IK: ")
            if mode == "FK":
                while rclpy.ok():
                    angs_str=input("Enter angles separated by space in order: (base shoulder elbow wrist gripper1 gripper 2)")
                    angs_deg = [int(a) for a in angs_str.strip().split()]
                    if len(angs_deg)==6:
                        node.move(angs_deg)
                    else:
                        print("incorrect # of angles")

            elif mode == "IK":
                while rclpy.ok():
                    x = float(input("Enter x (meters): "))
                    y = float(input("Enter y (meters): "))
                    z = float(input("Enter z (meters): "))
                    roll = float(input("Enter roll (degrees): "))
                    pitch = float(input("Enter pitch (degrees): "))
                    yaw = float(input("Enter yaw (degrees): "))
                    node.move_to_position(x, y, z,roll,pitch,yaw)
            else:
                print("incorrect mode")
            
        elif args[0]=="IK" and len(args)==7:
            node.move_to_position(float(args[1]), float(args[2]), float(args[3]),
                                  float(args[4]), float(args[5]), float(args[6]) )
        
        elif args[0] == "FK" and len(args)==7:
            node.move([int(args[1]), int(args[2]), int(args[3]),
                      int(args[4]), int(args[5]), int(args[6])])

        else:
            print("incorrect command line arguments")
            
    except (KeyboardInterrupt, EOFError):
        pass
    finally:
        node.destroy_node()
        rclpy.shutdown()


if __name__ == '__main__':
    main()
