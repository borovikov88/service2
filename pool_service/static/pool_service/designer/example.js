const POOL_EXAMPLE = {
  "format": "aqualine.pool-pilot/6",
  "project": {
    "name": "Пример — семейный переливной бассейн",
    "client": "",
    "shape": "custom",
    "L": 7.2,
    "W": 4.2,
    "notchL": 1.55,
    "notchW": 0.95,
    "points": [
      [
        0,
        0
      ],
      [
        7.2,
        0
      ],
      [
        7.2,
        2.7
      ],
      [
        5.7,
        2.7
      ],
      [
        5.7,
        4.2
      ],
      [
        0,
        4.2
      ]
    ],
    "type": "overflow",
    "free": 120,
    "wall": 220,
    "slab": 200,
    "floor": "flat",
    "d1": 1.35,
    "d2": 1.8,
    "split": 3.4,
    "channel": "rect",
    "gW": 200,
    "gD": 200,
    "gT": 200,
    "gBottom": 200,
    "slot": 45,
    "cover": 70,
    "pit": "none",
    "pL": 0.75,
    "pW": 0.6,
    "pD": 0.45,
    "pX": 5.15,
    "pY": 1.85,
    "pGap": 0.3,
    "stair": "half",
    "side": "left",
    "stairAlong": 2.1,
    "stairW": 1.7,
    "steps": [
      {
        "h": 150,
        "t": 320
      },
      {
        "h": 180,
        "t": 300
      },
      {
        "h": 180,
        "t": 300
      }
    ],
    "finish": "mosaic",
    "bulges": [
      0,
      0.42,
      0,
      0,
      0,
      0
    ],
    "zones": [
      {
        "construction": "fill",
        "anchors": [
          {
            "edge": 0,
            "t": 0
          },
          {
            "edge": 0,
            "t": 0.3124999999999999
          },
          {
            "edge": 4,
            "t": 0.5
          },
          {
            "edge": 5,
            "t": 0
          }
        ],
        "name": "Детская",
        "depth": 0.65,
        "transition": "steps",
        "n": 2,
        "run": 280,
        "points": [
          [
            0,
            0
          ],
          [
            2.249999999999999,
            0
          ],
          [
            2.85,
            4.2
          ],
          [
            0,
            4.2
          ]
        ]
      },
      {
        "construction": "profile",
        "anchors": [
          {
            "edge": 2,
            "t": 0
          },
          {
            "edge": 3,
            "t": 0
          },
          {
            "edge": 4,
            "t": 0
          },
          {
            "edge": 4,
            "t": 0.3596491228070176
          },
          {
            "edge": 0,
            "t": 0.5069444444444444
          },
          {
            "edge": 1,
            "t": 0
          }
        ],
        "name": "Взрослая",
        "depth": 1.8,
        "transition": "drop",
        "n": 2,
        "run": 280,
        "points": [
          [
            7.2,
            2.7
          ],
          [
            5.7,
            2.7
          ],
          [
            5.7,
            4.2
          ],
          [
            3.65,
            4.2
          ],
          [
            3.65,
            0
          ],
          [
            7.2,
            0
          ]
        ]
      }
    ],
    "room": "attached",
    "roomSide": "top",
    "roomEdge": 0,
    "roomAlong": 2.6400000000000006,
    "roomL": 2.4,
    "roomW": 1.8,
    "roomH": 2,
    "roomWall": 180,
    "roomSlab": 200,
    "roomRoof": 180,
    "roomDrop": 0,
    "gBaseT": 200,
    "gBottomPos": 50,
    "gNear": 0,
    "gHaunchRun": 0,
    "gHaunchDrop": 350,
    "gIncline": "sloped",
    "gSlotPos": 50,
    "gSeat": "on",
    "gSeatW": 150,
    "gSeatH": 150,
    "gSeatDrop": 250,
    "liningMaterial": "film",
    "flowMode": "turnover",
    "turnover": 6,
    "flowValue": 12,
    "jetFlow": 3.5,
    "skimFlow": 7,
    "skimSide": "left",
    "skimEdge": 0,
    "equipment": {
      "extra": [
        {
          "p": [
            3.9,
            1.35
          ],
          "kind": "drain",
          "id": "m-drain"
        },
        {
          "edge": 0,
          "along": 2.3040000000000003,
          "kind": "suction",
          "id": "m-suction"
        },
        {
          "edge": 0,
          "along": 4.5360000000000005,
          "steps": 4,
          "kind": "ladder",
          "id": "m-ladder"
        }
      ],
      "overflow": {
        "returns": null,
        "skimmers": null,
        "mount": "auto",
        "moves": {}
      },
      "skimmer": {
        "returns": null,
        "skimmers": null,
        "mount": "auto",
        "moves": {}
      },
      "lighting": {
        "ids": null,
        "edge": null,
        "moves": {}
      }
    },
    "hatch": "on",
    "hatchL": 700,
    "hatchW": 700,
    "hatchOffsetAlong": 0.85,
    "hatchOffsetAcross": 0.7562500000000001,
    "sump": "on",
    "sumpL": 0.5,
    "sumpW": 0.5,
    "sumpDepth": 0.5,
    "sumpWall": 150,
    "sumpSlab": 150,
    "sumpAlong": 0.1,
    "sumpAcross": 0.1
  }
}
;
