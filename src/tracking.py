"""Fixed-centre tracking. Times are in seconds, coordinates in source pixels."""
from collections import deque
import math


# key: default, lower bound, upper bound, UI increment
LIMITS = {
    'scaleX': (1.0, .25, 4., .05),
    'scaleY': (1.0, .25, 4., .05),
    'strength': (.30, .08, .50, .01),
    'rampPx': (64, 20, 200, 5),
    'holdPx': (4, 0, 8, 1),
    'feedbackMs': (25, 0, 60, 5),
    'leadMs': (25, 0, 40, 5),
    'maxLead': (40, 0, 80, 5),
    'noiseQ': (25000, 5000, 50000, 1000),
}


def settings(values=None):
    result = {}
    for key, (default, low, high, _) in LIMITS.items():
        v = values.get(key) if isinstance(values, dict) else None
        result[key] = type(default)(v) if type(v) in (float, int) and low <= v <= high else default
    if isinstance(values, dict) and values.get('motionCompensation') is True:
        result['motionCompensation'] = True
    return result


class HorizontalFilter:
    """Constant velocity Kalman filter with white acceleration noise."""
    def __init__(self, x):
        self.x, self.v = x, 0.
        self.p, self.c, self.s = 1., 0., 40000.
        self.manoeuvre = 0.
        self.last_x = x
        self.history = deque(maxlen=4)
        self.direction = 0

    def update(self, x, dt, camera, q):
        # A positive camera movement shifts a stationary detection to the left.
        delta = x - self.last_x + camera
        self.last_x = x
        self.history.append((delta, dt))
        dx = x - (self.x + dt*self.v - camera)
        p = self.p + dt*(2*self.c + dt*self.s)
        c = self.c + dt*self.s
        # Measurement variance = 1 px². Inflate process noise briefly on turns.
        self.manoeuvre = max(0., self.manoeuvre-dt)
        if abs(dx) > 3*math.sqrt(p+1.):
            self.manoeuvre = .050
        dv = q * dt * (200 if self.manoeuvre else 1)
        p += dv*dt*dt/3
        c += dv*dt/2
        self.p, self.c = p/(p+1), c/(p+1)
        self.s = max(0., self.s + dv - self.c*c)
        self.x = x - dx/(p+1)
        self.v = max(-1500., min(1500., self.v+self.c*dx))
        # A single contrary sample can cancel prediction but cannot reverse
        # it. Require sustained movement above the measurement noise floor.
        net = sum(d for d,_ in self.history)
        travel = sum(abs(d) for d,_ in self.history)
        if self.direction and (delta*self.direction < -1 or
                               abs(delta)+abs(self.history[-2][0]) < .75):
            self.direction = 0
            self.history.clear()
            self.history.append((delta, dt))
            # Discard the old extrapolated position as well as its velocity.
            # Otherwise the next fit can briefly swing back after a turn.
            self.x, self.v = x, 0.
            self.p, self.c, self.s = 1., 0., 40000.
            self.manoeuvre = 0.
        elif (len(self.history) >= 2 and abs(net) >= max(2.5, .68*travel)
              and self.v*net > 0 and abs(self.v) >= max(8., 1.5*math.sqrt(self.s))):
            self.direction = 1 if net > 0 else -1
        else:
            self.direction = 0

    def velocity(self):
        if not self.direction:
            return 0.
        # Limit residual speed when decelerating or after a sharp change.
        rate = sum(d for d,_ in self.history) / sum(t for _,t in self.history)
        return self.direction * min(abs(self.v), abs(rate)*1.15)


class PanVelocity:
    """Measure travel relative to scenery over a time window, not a frame count."""
    def __init__(self, q):
        self.window = max(.045, min(.090, .065 * (25000 / q)**.25))
        self.samples = deque(maxlen=64)
        self.velocity = 0.
        self.last_valid = None

    def update(self, stamp, dt, delta, pan):
        if pan is None or not math.isfinite(pan):
            if self.last_valid is None or stamp-self.last_valid > .030:
                self.samples.clear()
                self.velocity = 0.
            else:
                # A missing optical measurement is not a zero-velocity sample.
                self.velocity *= math.exp(-dt/.045)
            return self.velocity
        movement = delta + pan
        self.last_valid = stamp
        if abs(movement) > 3 + 1500*dt:
            self.samples.clear()
            self.velocity = 0.
            return 0.
        self.samples.append((stamp, dt, movement))
        while stamp-self.samples[0][0] >= self.window:
            self.samples.popleft()
        # Cancel old momentum quickly, but require confirmation before reversing.
        recent = [s for s in self.samples if stamp-s[0] < .018]
        net = sum(s[2] for s in recent)
        elapsed = sum(s[1] for s in recent)
        if self.velocity and (net*math.copysign(1.,self.velocity) < -1.5 or
                              (elapsed >= .016 and abs(net) < .65)):
            self.velocity = 0.
            self.samples.clear()
            return 0.
        span = sum(s[1] for s in self.samples)
        travel = sum(s[2] for s in self.samples)
        if span >= .022 and len(self.samples) >= 2:
            # A detection alternating by one pixel around the same centre
            # spans two pixels without representing sustained travel.
            if abs(travel) < max(3., .60*sum(abs(s[2]) for s in self.samples)):
                self.velocity = 0.
            else:
                self.velocity = max(-1500., min(1500., travel/span))
        return self.velocity


class Controller:
    """Estimate motion still in transit separately from the observed head."""
    def __init__(self, params, speed, feedback):
        self.params = params
        self.scale = params['scaleX'], params['scaleY']
        self.limit = 12 * speed / 100
        self.gain = params['strength'] * speed / 175
        self.commands = deque()
        self.feedback = feedback
        self.compensate = params.get('motionCompensation', False)
        self.fallback = None
        self.turns = deque(maxlen=6)
        self.last_sign = 0
        self.horizontal_gain = 1.
        self.delay = params['feedbackMs']/1000
        self.probe = None
        self.stamp = None
        self.filter = None
        self.lead = 0.
        self.confirmed = False
        self.stride = 0.
        self.braking = False
        self.pan_ratio = 1.
        self.pan_samples = deque(maxlen=32)
        self.settled = False
        self.near_since = None
        self.drift_since = None
        self.drift = deque(maxlen=48)
        self.hold_radius = 0.
        self.damping = 1.

    def _response(self, xy, stamp):
        # Use a naturally occurring first step only. A slower response can
        # extend the estimate for this track, never change the saved setting.
        if self.probe is None:
            return
        pos, t0, x, y = self.probe
        elapsed = stamp-t0
        if elapsed > .050:
            self.probe = None
        elif (pos[0]-xy[0])*x + (pos[1]-xy[1])*y >= .6*(x*x+y*y):
            self.delay = max(self.delay, elapsed-.002)
            self.probe = None

    def observe(self, xy, stamp, width, changed, pan=None):
        dt = stamp-self.stamp if self.stamp is not None else 0.
        self.stamp = stamp
        if not 0 < dt <= .050:
            self.commands.clear()
        self.first = changed or not 0 < dt <= .050
        if self.first:
            self.delay = self.params['feedbackMs']/1000
            self.probe = None
        previous_xy = xy if self.first else self.xy
        self.xy = xy
        self._response(xy, stamp)
        # Estimate which steps have appeared in the captured frame, including
        # sub-frame delays. No commands are replayed by this queue.
        delay = self.delay
        camera = camera_y = px = py = 0.
        for cmd in self.commands:
            t, x, y, previous = cmd
            seen = min(1., max(previous, 1. + (stamp-t-delay)/.008))
            camera += (seen-previous)*x
            camera_y += (seen-previous)*y
            px += (1-seen)*x
            py += (1-seen)*y
            cmd[3] = seen
        while self.commands and self.commands[0][3] == 1.:
            self.commands.popleft()
        self.lead = 0.
        self.confirmed = False
        self.stride = 0.
        self.braking = False
        if self.compensate and (self.first or self.filter is None):
            self.pan_samples.clear()
            self.pan_ratio = self.horizontal_gain = 1.
            self.filter = PanVelocity(self.params['noiseQ'])
            self.fallback = None
            self.turns.clear()
            self.last_sign = 0
        elif self.compensate:
            if self.feedback and pan is not None:
                self._update_scale(stamp, camera, pan)
                # External camera movement must not cause runaway inverse gain.
                self.pan_ratio = min(1.5, max(.70, self.pan_ratio))
            old = self.filter.velocity
            v = self.filter.update(stamp,dt,xy[0]-previous_xy[0],pan)
            # With no texture for a sustained interval, discard the optical
            # estimate. Start a fresh, conservative estimate from the observed
            # centres and previously issued steps, as in the legacy controller.
            if self.feedback and pan is None and not self.filter.samples and dt <= .025:
                if self.fallback is None:
                    self.fallback = HorizontalFilter(xy[0])
                    self.pan_samples.clear()
                else:
                    self.fallback.update(xy[0],dt,camera*self.pan_ratio,self.params['noiseQ'])
                    v = self.fallback.velocity() * .75
            else:
                self.fallback = None
            self.braking = bool(old and old*v <= 0)
            cap = min(width, self.params['maxLead'])
            self.lead = max(-cap, min(cap, v*self.params['leadMs']/1000))
            if self.lead:
                # One output interval of travel, separate from latency prediction.
                self.stride = math.copysign(min(abs(self.lead), abs(v)*min(.020,max(.008,dt))), v)
            self.confirmed = bool(pan is not None and abs(pan) >= .75 and
                                  pan*camera > 0 and pan*v > 0)
        elif changed or self.filter is None or not 0 < dt <= .025:
            self.pan_samples.clear()
            self.pan_ratio = 1.
            self.filter = HorizontalFilter(xy[0])
        else:
            f = self.filter
            adaptive = self.feedback and self.params['leadMs'] and self.params['maxLead']
            if adaptive:
                self._update_scale(stamp, camera, pan)
            camera *= self.pan_ratio
            prior_velocity = f.velocity()
            f.update(xy[0], dt, camera if pan is None else pan, self.params['noiseQ'])
            velocity = f.velocity()
            # A sharp turn cancels extrapolation. Brake outstanding motion
            # only when the observed error also calls for a correction.
            if adaptive and pan is not None and prior_velocity:
                delta = f.history[-1][0]
                expected = abs(prior_velocity)*dt
                self.braking = (prior_velocity*delta < 0 and expected > 1.2
                                and abs(delta) > max(1.5, expected*.35)
                                and px*prior_velocity > 0)
            # A matched, moving background distinguishes sustained tracking
            # from a frozen input. Never infer this from issued steps alone.
            self.confirmed = (pan is not None and abs(pan) >= .75 and
                              pan*camera > 0 and pan*velocity > 0 and
                              abs(pan-camera) <= max(.8, abs(camera)*.4))
            if velocity:
                cap = min(width, self.params['maxLead'])
                self.lead = max(-cap, min(cap, velocity*self.params['leadMs']/1000))
                # Fast camera motion makes the compensated speed less reliable.
                if pan is None:
                    self.lead *= min(1., 4/max(1., abs(camera)))
                elif (self.feedback and abs(sum(d for d,_ in f.history)) >= 4.5
                      and f.history[-1][0]*velocity >= 0):
                    # Carry the measured horizontal motion over one update.
                    # The time and lead caps still apply when frames arrive late.
                    self.stride = .68 * self.lead * min(.65, dt/.025)
        self.pending = px*self.pan_ratio, py
        self.delta = (xy[0]-previous_xy[0]+(camera if pan is None else pan),
                      xy[1]-previous_xy[1]+camera_y)

    def stabilize(self, dx, dy, width, pan):
        """Enter on a settled observation. Leave on real motion or a larger error."""
        radius = self.params['holdPx']
        self.damping = 1.
        if self.first or not radius:
            self.near_since = None
            self.drift_since = None
            self.settled = False
        if not radius:
            return False
        distance = math.hypot(dx, dy)
        if not self.settled:
            if distance > 2 or self.stride or math.hypot(*self.pending) > 2:
                self.near_since = None
                return False
            if self.near_since is None:
                self.near_since = self.stamp
            if self.stamp - self.near_since < .020:
                return False
            self.settled = True
            self.drift.clear()
            # Keep the boundary fixed through box-width jitter.
            self.hold_radius = max(2., min(radius, .4*width))

        # Sum compensated motion over time so a slow walk also releases the
        # hold. One abrupt displacement alone is not evidence of a walk.
        self.drift.append((self.stamp, *self.delta, pan is not None))
        while self.stamp - self.drift[0][0] > .110:
            self.drift.popleft()
        moving = False
        if distance > self.hold_radius:
            for axis in (1, 2):
                samples = [row[axis] for row in self.drift]
                net = sum(samples)
                reliable = (axis == 1 and pan is not None
                            and sum(row[3] for row in self.drift) >= .75*len(self.drift))
                if (abs(net) >= max(3 if reliable else 7, .70*sum(map(abs,samples)))
                        and sum(d*net > 0 and abs(d) >= .2 for d in samples) >= 3
                        and (reliable or distance > self.hold_radius+4)):
                    moving = True
                    break
        outer = 2*self.hold_radius + 8
        if moving or distance >= outer:
            self.settled = False
            self.near_since = None
            self.drift_since = None
            return False
        # Do not feed short camera disturbances back into the prediction.
        self.lead = self.stride = 0.
        self.braking = False
        remaining = math.hypot(dx-self.pending[0], dy-self.pending[1])
        excess = min(distance, remaining) - self.hold_radius
        if excess <= 0:
            self.drift_since = None
            return True
        # Near the boundary wait for a persistent error, and let the previous
        # correction appear on screen before issuing another small step.
        if self.drift_since is None:
            self.drift_since = self.stamp
        if self.commands and excess <= 6:
            return True
        if self.stamp-self.drift_since < .025*max(0., min(1., (6-excess)/3)):
            return True
        t = excess / (outer - self.hold_radius)
        self.damping = .30 + .70*t*t*(3-2*t)
        return False

    def _update_scale(self, stamp, camera, pan):
        # Compare integrated movement, not individual frames: one capture can
        # contain two steps or none. Only learn from sustained one-way pans.
        # The factor belongs to this track and never changes the user setting.
        samples = self.pan_samples
        if pan is None:
            return
        samples.append((stamp, camera, pan))
        while samples and stamp - samples[0][0] > .12:
            samples.popleft()
        if len(samples) < 7 or stamp-samples[0][0] < .070:
            return
        commanded = sum(x for _,x,_ in samples)
        measured = sum(y for _,_,y in samples)
        if (abs(commanded) < 24 or abs(measured) < 9 or measured*commanded <= 0 or
                abs(commanded) < .9*sum(abs(x) for _,x,_ in samples) or
                abs(measured) < .85*sum(abs(y) for _,_,y in samples)):
            return
        ratio = max(.40, min(1.60, measured/commanded))
        self.pan_ratio += .12*(ratio-self.pan_ratio)

    def step(self, dx, dy):
        x = dx - self.pending[0] + self.lead
        y = dy - self.pending[1]
        # Only sustained, camera-compensated motion can cross the dead zone.
        if not self.stride and x*dx <= 0:
            x = 0.
        if y*dy <= 0:
            y = 0.
        if not self.stride and math.hypot(x, y) <= 2:
            return 0, 0
        ax, ay = x*self.scale[0], y*self.scale[1]
        # Smoothstep from fine correction to fast acquisition. Subtract
        # in-flight movement before choosing the speed to start braking early.
        distance = min(math.hypot(dx, dy), math.hypot(x, y))
        t = min(1., distance/self.params['rampPx'])
        curve = t*t*(3-2*t)
        gain = self.gain * (.78 + .52*curve) * self.damping
        if self.compensate and self.stamp is not None:
            # Distinguish repeated reversals of the residual from a single turn.
            if abs(x) >= 3:
                sign = 1 if x > 0 else -1
                if self.last_sign and self.last_sign != sign:
                    self.turns.append(self.stamp)
                self.last_sign = sign
            while self.turns and self.stamp-self.turns[0] > .25:
                self.turns.popleft()
            self.horizontal_gain = 1. / (1. + .45*max(0,len(self.turns)-1))
            ax = ax*gain*self.horizontal_gain + self.stride*self.scale[0]
            if abs(dy) <= 2:
                ay = 0.
        elif self.stride:
            # Velocity feed-forward plus a damped position correction. Brake
            # if the prediction would cross beyond the near-centre band.
            correction = self.gain * (.65 + .55*min(1., abs(x)/14))
            ax = ax*correction + self.stride*self.scale[0]
            if ax*self.stride < 0 or (ax*dx < 0 and abs(dx) > min(7., abs(self.lead)*.6)):
                ax = 0.
            if abs(dy) <= 2:
                ay = 0.
        else:
            if self.lead * dx > 0:
                ax *= 1 + .5*min(1., abs(self.lead)/4)*(1-curve)
            ax *= gain
        if not self.compensate and self.braking and ax*self.pending[0] < 0:
            ax = x*self.scale[0]*min(.55, 1.8*self.gain)
        ax /= self.pan_ratio
        ay *= gain
        k = self.limit/max(self.limit,math.hypot(ax,ay))
        sx, sy = round(ax*k), round(ay*k)
        if not (sx or sy):
            if self.stride or (self.settled and self.commands):
                return 0, 0
            if abs(ax) >= abs(ay):
                sx = 1 if ax > 0 else -1
            else:
                sy = 1 if ay > 0 else -1
        if self.feedback:
            px, py = sx/self.scale[0], sy/self.scale[1]
            if self.first and self.delay and math.hypot(px,py) >= 6:
                self.probe = self.xy, self.stamp, px, py
            self.commands.append([self.stamp, px, py, 0.])
        return sx, sy
